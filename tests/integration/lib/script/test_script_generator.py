import asyncio
import json
import logging
import re
import threading
from pathlib import Path
from typing import cast

import pytest

from lib.artifacts.artifact_activation import activate_artifact_target_state
from lib.config.resolver import ConfigResolver
from lib.generation.video_request_facts import (
    ENDPOINT_FIXED_PLANNING_DURATIONS,
    VideoRequestFacts,
    VideoRequestFactsError,
    VideoRequestFactsFailure,
)
from lib.project.project_migrations import CURRENT_SCHEMA_VERSION
from lib.script.script_document import finish_script_document, prepare_script_entries
from lib.script.script_generator import AdScriptRejected, PlanningVideoFacts, ScriptGenerator, UnitDurationOffTier
from lib.script.script_models import item_duration
from lib.script.script_review import content_fingerprint, script_plan_path
from lib.speech.speech_composition import SpeechAdmissionError
from tests.factories import make_video_request_facts
from tests.fakes import FakeConfigResolver, FakeTextGenerator
from tests.speech_contract_cases import SPEECH_CONTRACT_CASES, SpeechContractCase


def _write(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _write_json(path: Path, payload: dict):
    _write(path, json.dumps(payload, ensure_ascii=False, indent=2))


def _write_project_json(project_path: Path, payload: dict) -> None:
    """写一份生产形态的 project.json。

    ProjectManager 建项目时恒写 schema_version 与 generation_mode，分集账本则在剧本落盘前
    就已绑定；缺任一项的项目在生产里不存在，产物清单与类型化 basis 都会据此拒绝。
    """
    _write_json(
        project_path / "project.json",
        {
            "schema_version": CURRENT_SCHEMA_VERSION,
            "generation_mode": "storyboard",
            "episodes": [{"episode": 1, "title": "第一集", "script_file": "scripts/episode_1.json"}],
            **payload,
        },
    )


def _activate_project_artifacts(project_path: Path, episode: int = 1) -> None:
    """补齐该集的溯源输入后，对项目做一次全量产物激活。

    产物清单是读取已生成产物的唯一口径：落盘本身不代表已登记，未登记的 script_plan 不能进入付费调用。
    ``episode`` 只决定补写哪一集的 ``source/episode_{episode}.txt``；登记范围是整个项目。
    """
    source = project_path / "source" / f"episode_{episode}.txt"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("原文", encoding="utf-8")
    activate_artifact_target_state(project_path, bump_schema=False)


def _valid_narration_response() -> dict:
    return {
        "episode": 1,
        "title": "第一集",
        "content_mode": "narration",
        "duration_seconds": 4,
        "summary": "摘要",
        "novel": {"title": "小说", "chapter": "1"},
        "segments": [
            {
                "segment_id": "E1S01",
                "duration_seconds": 4,
                "segment_break": False,
                "novel_text": "原文",
                "characters_in_segment": ["姜月茴"],
                "image_prompt": {
                    "scene": "场景",
                    "composition": {
                        "shot_type": "Medium Shot",
                        "lighting": "暖光",
                        "ambiance": "薄雾",
                    },
                },
                "video_prompt": {
                    "action": "转身",
                    "camera_motion": "Static",
                    "ambiance_audio": "风声",
                    "dialogue": [],
                },
            }
        ],
    }


def _write_drama_ledger_project(project_path: Path, episodes: list[dict], characters: dict | None = None) -> None:
    """写一个带分集账本条目的最小 drama 项目 project.json。"""
    _write_project_json(
        project_path,
        {
            "title": "项目",
            "content_mode": "drama",
            "overview": {},
            "characters": characters or {},
            "style": "古风",
            "style_description": "cinematic",
            "episodes": episodes,
        },
    )


def _drama_project(tmp_path):
    """造一个最小 drama 项目，返回项目路径；时长档位由视频请求事实提供，与项目字段无关。"""
    project_path = tmp_path / "projects" / "demo"
    _write_drama_ledger_project(
        project_path,
        [{"episode": 1, "title": "第一集", "script_file": "scripts/episode_1.json"}],
        characters={"姜月茴": {}},
    )
    return project_path


def _drama_script_plan_content() -> dict:
    """drama script_plan 结构化内容：含 utterances + source_text + scene_description（视觉改编）。"""
    return {
        "title": "第一集",
        "scenes": [
            {
                "scene_id": "E1S01",
                "duration_seconds": 8,
                "segment_break": False,
                "characters_in_scene": ["姜月茴"],
                "scenes": [],
                "props": [],
                "scene_description": "姜月茴立于庭院，目光沉静，晨光斜照。",
                "utterances": [{"kind": "dialogue", "speaker": "姜月茴", "text": "你来了。"}],
                "source_text": "姜月茴缓步走进庭院，抬眼望来。",
            }
        ],
    }


def _drama_visual_response() -> dict:
    """drama prompt_authoring 视觉层响应：仅 scene_id + image_prompt + video_prompt（无 dialogue）。"""
    return {
        "scenes": [
            {
                "scene_id": "E1S01",
                "image_prompt": {
                    "scene": "场景",
                    "composition": {"shot_type": "Medium Shot", "lighting": "暖光", "ambiance": "薄雾"},
                },
                "video_prompt": {"action": "转身", "camera_motion": "Static", "ambiance_audio": "风声"},
            }
        ],
    }


def _fake_text_generator(response_text: str = "{}") -> FakeTextGenerator:
    return FakeTextGenerator(response_text)


class TestScriptGenerator:
    @pytest.fixture(autouse=True)
    def _fixed_tier_facts(self, video_request_facts) -> None:
        """本类用例不关心档位分支：视频请求事实固定给 4/6/8 三档。需要收窄档位的用例就地覆盖事实。"""

    async def test_build_prompt_renders_pending_formal_segments(self, tmp_path):
        """build_prompt 无需 client 即可使用（dry-run 模式）：narration 渲染正式剧本里待编写分镜的内容字段。"""
        project_path = tmp_path / "projects" / "demo"
        _write_project_json(
            project_path,
            {
                "title": "项目",
                "content_mode": "narration",
                "overview": {"synopsis": "概述"},
                "characters": {"姜月茴": {}},
                "clues": {"玉佩": {}},
                "style": "古风",
                "style_description": "cinematic",
            },
        )
        _write_script_plan_json(project_path, 1, [_script_plan_seg("E1S01", "第一段原文，逐字保留。", duration=4)])
        await _materialized_script(project_path)

        generator = ScriptGenerator(project_path, config_resolver=_resolver())
        prompt = await generator.build_prompt(1)

        assert "E1S01" in prompt
        assert "第一段原文，逐字保留。" in prompt
        assert "姜月茴" in prompt

    async def test_build_prompt_appends_user_instructions(self, tmp_path):
        """instructions 以中性「附加指令」分节追加到 prompt 末尾；未传时无该分节。"""
        project_path = tmp_path / "projects" / "demo"
        _write_project_json(
            project_path,
            {
                "title": "项目",
                "content_mode": "narration",
                "overview": {"synopsis": "概述"},
                "characters": {"姜月茴": {}},
                "style": "古风",
                "style_description": "cinematic",
            },
        )
        _write_script_plan_json(project_path, 1, [_script_plan_seg("E1S01", "第一段原文，逐字保留。", duration=4)])
        await _materialized_script(project_path)

        generator = ScriptGenerator(project_path, config_resolver=_resolver())

        plain = await generator.build_prompt(1)
        assert "# 附加指令" not in plain

        prompt = await generator.build_prompt(1, instructions="多给人物面部特写")
        assert prompt.endswith("# 附加指令\n多给人物面部特写")

    async def test_narration_prompt_authoring_build_prompt_uses_project_source_language(self, tmp_path):
        """narration prompt_authoring（视觉层）prompt 的输出语言须取项目 source_language（与 drama 同口径），非中文项目不得回落中文。"""
        project_path = tmp_path / "projects" / "demo"
        _write_project_json(
            project_path,
            {
                "title": "项目",
                "content_mode": "narration",
                "overview": {"synopsis": "概述"},
                "characters": {"姜月茴": {}},
                "style": "古风",
                "style_description": "cinematic",
                "source_language": "English",
            },
        )
        _write_script_plan_json(project_path, 1, [_script_plan_seg("E1S01", "verbatim source line.", duration=4)])
        await _materialized_script(project_path)

        generator = ScriptGenerator(project_path, config_resolver=_resolver())
        prompt = await generator.build_prompt(1)

        assert "所有字符串值必须使用 English" in prompt
        assert "所有字符串值必须使用 中文" not in prompt

    async def test_load_script_plan_drama_missing_raises_without_fallback(self, tmp_path):
        """drama 集缺 script_plan_normalized_script.json 时显式报错；不得降级改读 narration 的拆分表。"""
        project_path = tmp_path / "projects" / "demo"
        _write_project_json(
            project_path,
            {
                "title": "项目",
                "content_mode": "drama",
                "overview": {},
                "characters": {},
                "clues": {},
            },
        )
        _write(project_path / "drafts" / "episode_1" / "script_plan_segments.md", "其他模式中间文件")

        generator = ScriptGenerator(project_path)
        with pytest.raises(FileNotFoundError, match=re.escape("script_plan_normalized_script.json")):
            await generator.materialize_script_plan(
                1,
                expected_plan_revision="sha256-v1:" + "0" * 64,
                expected_script_fingerprint=None,
                project_update=lambda _project: None,
            )

    @pytest.mark.parametrize(
        ("episode", "raw_payload", "expected_match"),
        [
            pytest.param(1, "[]", "顶层应为对象", id="non_dict_top_level"),
            pytest.param(1, {"title": "第一集", "scenes": {}}, "scenes 必须是非空", id="non_list_scenes"),
            pytest.param(1, {"title": "第一集", "scenes": []}, "scenes 必须是非空", id="empty_scenes"),
            pytest.param(
                1, {"title": "第一集", "scenes": [{"scene_id": "E1S01"}, 42]}, "必须是分镜对象", id="non_dict_scene"
            ),
            pytest.param(
                1, {"title": "第一集", "scenes": [{"scene_id": ""}]}, "scene_id 必须是非空字符串", id="empty_scene_id"
            ),
            pytest.param(
                2,
                {"title": "第二集", "scenes": [{"scene_id": "E1S02_1"}, {"scene_id": "E2S02_1"}]},
                "改写到 episode=2 后重复",
                id="rewritten_scene_id_collision",
            ),
        ],
    )
    async def test_drama_script_plan_materialization_rejects_malformed_plan(
        self, tmp_path, episode: int, raw_payload: str | dict, expected_match: str
    ):
        """drama script_plan 结构畸形或改写集号后撞车时，在内容确认转换入口 fail-loud。"""
        project_path = tmp_path / "projects" / "demo"
        _write_drama_ledger_project(
            project_path,
            [{"episode": episode, "title": f"第{episode}集", "script_file": f"scripts/episode_{episode}.json"}],
        )
        if isinstance(raw_payload, str):
            _write(project_path / "drafts" / f"episode_{episode}" / "script_plan_normalized_script.json", raw_payload)
            _activate_project_artifacts(project_path, episode)
        else:
            _write_drama_script_plan_json(project_path, episode, raw_payload)
        generator = ScriptGenerator(project_path, config_resolver=_resolver())
        with pytest.raises(ValueError, match=expected_match):
            await _materialize(generator, episode)

    @pytest.mark.parametrize(
        ("facts", "duration_mode"),
        [
            pytest.param(
                make_video_request_facts(supported_durations=(4, 6, 8), allowed_durations=(8,)),
                ("value", 4),
                id="int-out-of-constrained-set",
            ),
            pytest.param(
                make_video_request_facts(supported_durations=(4, 6, 8), allowed_durations=(8,)),
                ("value", "4"),
                id="numeric-string",
            ),
            pytest.param(
                make_video_request_facts(supported_durations=(4, 6, 8), allowed_durations=(8,)),
                ("value", 4.0),
                id="integral-float",
            ),
            pytest.param(
                make_video_request_facts(
                    provider_id="minimax",
                    model_id="MiniMax-Hailuo-2.3",
                    supported_durations=(6, 10),
                    allowed_durations=(6,),
                ),
                ("absent", None),
                id="absent-uses-declared-default",
            ),
            pytest.param(
                make_video_request_facts(
                    provider_id="minimax",
                    model_id="MiniMax-Hailuo-2.3",
                    supported_durations=(6, 10),
                    allowed_durations=(6,),
                ),
                ("value", None),
                id="null-uses-declared-default",
            ),
        ],
    )
    async def test_drama_materialization_rejects_script_plan_duration_out_of_constrained_set(
        self, tmp_path, set_video_request_facts, facts, duration_mode
    ):
        """drama script_plan 时长（含可强转字符串/浮点、缺键/null 落默认）越出收窄档位时在转换入口 fail-loud。"""
        set_video_request_facts(facts)
        project_path = _drama_project(tmp_path)

        content = _drama_script_plan_content()
        kind, value = duration_mode
        if kind == "absent":
            del content["scenes"][0]["duration_seconds"]
        else:
            content["scenes"][0]["duration_seconds"] = value
        _write_drama_script_plan_json(project_path, 1, content)
        generator = ScriptGenerator(project_path, config_resolver=_resolver())
        with pytest.raises(ValueError, match="script_plan 已定分镜时长非法"):
            await _materialize(generator)

    async def test_drama_materialization_accepts_script_plan_duration_within_constrained_set(
        self, tmp_path, set_video_request_facts
    ):
        """事实收窄到只剩 8 秒时 8 秒仍合法——收窄后集合的成员不得被这道校验误拒。"""
        set_video_request_facts(make_video_request_facts(supported_durations=(4, 6, 8), allowed_durations=(8,)))
        project_path = _drama_project(tmp_path)
        _write_drama_script_plan_json(project_path, 1, _drama_script_plan_content())

        payload = await _materialized_script(project_path)
        assert payload["scenes"][0]["duration_seconds"] == 8

    async def test_drama_prompt_authoring_build_prompt_renders_formal_scene_content(self, tmp_path):
        """drama prompt_authoring（视觉层）build_prompt 把正式剧本里待编写分镜的内容字段渲染入 prompt，仅求视觉字段。"""
        project_path = tmp_path / "projects" / "demo"
        _write_drama_ledger_project(
            project_path,
            [{"episode": 1, "title": "第一集", "script_file": "scripts/episode_1.json"}],
            characters={"姜月茴": {}},
        )
        _write_drama_script_plan_json(project_path, 1, _drama_script_plan_content())
        await _materialized_script(project_path)

        generator = ScriptGenerator(project_path, config_resolver=_resolver())
        prompt = await generator.build_prompt(1)

        assert "E1S01" in prompt
        assert "视觉改编：姜月茴立于庭院，目光沉静，晨光斜照。" in prompt
        assert "姜月茴缓步走进庭院" in prompt
        assert "你来了。" in prompt

    async def test_drama_prompt_authoring_build_prompt_omits_outline(self, tmp_path):
        """分集大纲驱动脚本规划的内容生成；prompt_authoring 视觉层 prompt 不渲染大纲段。"""
        project_path = tmp_path / "projects" / "demo"
        _write_drama_ledger_project(
            project_path,
            [
                {
                    "episode": 1,
                    "title": "初入江湖",
                    "script_file": "scripts/episode_1.json",
                    "hook": "少年坠崖生死未卜",
                    "outline": {"story_beats": ["少年下山"], "next_episode_teaser": "崖底神秘人出手相救"},
                    "ledger_status": "planned",
                },
            ],
            characters={"姜月茴": {}},
        )
        _write_drama_script_plan_json(project_path, 1, _drama_script_plan_content())
        await _materialized_script(project_path)

        generator = ScriptGenerator(project_path, config_resolver=_resolver())
        prompt = await generator.build_prompt(1)

        assert "少年坠崖生死未卜" not in prompt

    async def test_drama_prompt_authoring_build_prompt_uses_project_source_language(self, tmp_path):
        """prompt_authoring 视觉层 prompt 的输出语言须取项目 source_language，非中文项目不得回落中文。"""
        project_path = tmp_path / "projects" / "demo"
        _write_drama_ledger_project(
            project_path,
            [{"episode": 1, "title": "第一集", "script_file": "scripts/episode_1.json"}],
            characters={"姜月茴": {}},
        )
        project_json_path = project_path / "project.json"
        payload = json.loads(project_json_path.read_text(encoding="utf-8"))
        payload["source_language"] = "English"
        _write_json(project_json_path, payload)
        _write_drama_script_plan_json(project_path, 1, _drama_script_plan_content())
        await _materialized_script(project_path)

        generator = ScriptGenerator(project_path, config_resolver=_resolver())
        prompt = await generator.build_prompt(1)

        assert "所有字符串值必须使用 English" in prompt
        assert "所有字符串值必须使用 中文" not in prompt

    async def test_generate_ad_invalid_json_raises(self, tmp_path):
        project_path = tmp_path / "projects" / "demo"
        _write_ad_project(project_path)

        generator = ScriptGenerator(project_path, generator=_fake_text_generator("not-json"))
        with pytest.raises(AdScriptRejected, match=r"JSON 解析失败"):
            await generator.generate(1)

    async def test_generate_writes_script_and_metadata(self, tmp_path):
        """待编写分镜补上视觉层并清除标记：内容字段逐字保留，metadata 刷新 generator、保留 created_at。"""
        project_path = tmp_path / "projects" / "demo"
        _write_project_json(
            project_path,
            {
                "title": "项目",
                "content_mode": "narration",
                "overview": {},
                "characters": {"姜月茴": {}},
                "clues": {"玉佩": {}},
                "style": "古风",
                "style_description": "cinematic",
            },
        )
        _write_script_plan_json(
            project_path,
            1,
            [{**_script_plan_seg("E1S01", "原样保留的小说原文。", duration=4), "characters_in_segment": ["姜月茴"]}],
        )
        converted = await _materialized_script(project_path)

        fake = _fake_text_generator(json.dumps(_narration_visual_response(["E1S01"]), ensure_ascii=False))
        generator = ScriptGenerator(project_path, generator=fake, config_resolver=_resolver())
        output = await generator.generate(1)

        payload = json.loads(output.read_text(encoding="utf-8"))
        assert output == project_path / "scripts" / "episode_1.json"
        assert payload["episode"] == 1
        seg = payload["segments"][0]
        assert seg["novel_text"] == "原样保留的小说原文。"
        assert seg["characters_in_segment"] == ["姜月茴"]
        assert seg["image_prompt"]["scene"] == "画面"
        assert "pending_authoring" not in seg
        assert payload["metadata"]["generator"] == "fake-text"
        assert payload["metadata"]["created_at"] == converted["metadata"]["created_at"]

    @pytest.mark.parametrize("content_mode", ["narration", "drama"])
    async def test_generate_reads_formal_baseline_without_blocking_event_loop(
        self, tmp_path, monkeypatch, content_mode
    ):
        project_path = tmp_path / "projects" / "demo"
        if content_mode == "narration":
            _write_project_json(
                project_path,
                {
                    "title": "项目",
                    "content_mode": "narration",
                    "overview": {},
                    "characters": {},
                    "style": "古风",
                    "style_description": "cinematic",
                },
            )
            _write_script_plan_json(project_path, 1, [_script_plan_seg("E1S01", "原文", duration=4)])
            response = _narration_visual_response(["E1S01"])
        else:
            _write_drama_ledger_project(
                project_path,
                [{"episode": 1, "title": "第一集", "script_file": "scripts/episode_1.json"}],
                characters={"姜月茴": {"description": "", "character_sheet": ""}},
            )
            _write_drama_script_plan_json(project_path, 1, _drama_script_plan_content())
            response = _drama_visual_response()
        await _materialized_script(project_path)

        loop_tick = threading.Event()
        provider_saw_tick: list[bool] = []

        class _OrderedTextGenerator(FakeTextGenerator):
            async def generate(self, request, project_name=None, *, require_complete: bool = False):
                provider_saw_tick.append(loop_tick.is_set())
                return await super().generate(request, project_name, require_complete=require_complete)

        generator = ScriptGenerator(
            project_path,
            generator=_OrderedTextGenerator(json.dumps(response, ensure_ascii=False)),
            config_resolver=cast(ConfigResolver, FakeConfigResolver()),
        )

        formal_path = project_path / "scripts" / "episode_1.json"
        baseline_started = threading.Event()
        release_baseline = threading.Event()
        loop_thread = threading.get_ident()
        baseline_thread: list[int] = []
        original_read_bytes = Path.read_bytes

        def blocking_read_bytes(path: Path) -> bytes:
            if path == formal_path and not baseline_started.is_set():
                baseline_thread.append(threading.get_ident())
                baseline_started.set()
                release_baseline.wait()
            return original_read_bytes(path)

        monkeypatch.setattr(Path, "read_bytes", blocking_read_bytes)
        loop = asyncio.get_running_loop()

        def coordinate() -> None:
            baseline_started.wait()
            if baseline_thread == [loop_thread]:
                release_baseline.set()
                return

            def tick_and_release() -> None:
                loop_tick.set()
                release_baseline.set()

            loop.call_soon_threadsafe(tick_and_release)

        coordinator = threading.Thread(target=coordinate)
        coordinator.start()
        await generator.generate(1)
        coordinator.join()

        assert baseline_thread
        assert baseline_thread != [loop_thread]
        assert provider_saw_tick == [True]

    async def test_conversion_rejects_an_unregistered_formal_script_plan(self, tmp_path):
        """脚本规划未登记进产物清单：转换拒绝读取，不落正式剧本。"""
        project_path = tmp_path / "projects" / "demo"
        _write_project_json(
            project_path,
            {
                "schema_version": CURRENT_SCHEMA_VERSION,
                "title": "项目",
                "content_mode": "narration",
                "generation_mode": "storyboard",
                "source_kind": "novel",
                "source_language": "中文",
                "overview": {},
                "characters": {},
                "scenes": {},
                "props": {},
                "style": "古风",
                "style_description": "cinematic",
                "episodes": [{"episode": 1, "title": "第一集", "script_file": "scripts/episode_1.json"}],
            },
        )
        _write_script_plan_json(
            project_path, 1, [_script_plan_seg("E1S01", "未登记的正式原文。", duration=4)], register=False
        )

        with pytest.raises(ValueError, match=r"script_plan artifact is not registered"):
            await _materialize(ScriptGenerator(project_path, config_resolver=_resolver()))

        assert not (project_path / "scripts" / "episode_1.json").exists()

    async def test_conversion_injects_hook_and_teaser_from_ledger(self, tmp_path):
        """正式剧本的集级 hook / next_episode_teaser 元数据来自分集账本（经写盘严格校验）。"""
        project_path = tmp_path / "projects" / "demo"
        _write_drama_ledger_project(
            project_path,
            [
                {
                    "episode": 1,
                    "title": "初入江湖",
                    "script_file": "scripts/episode_1.json",
                    "hook": "少年坠崖生死未卜",
                    "outline": {
                        "story_beats": ["少年下山"],
                        "next_episode_teaser": "崖底神秘人出手相救",
                    },
                    "ledger_status": "planned",
                },
            ],
            characters={"姜月茴": {}},
        )
        _write_drama_script_plan_json(project_path, 1, _drama_script_plan_content())

        payload = await _materialized_script(project_path)

        assert payload["hook"] == "少年坠崖生死未卜"
        assert payload["next_episode_teaser"] == "崖底神秘人出手相救"

    async def test_conversion_without_ledger_hook_leaves_fields_null(self, tmp_path):
        """旧式条目（账本无钩子/预告）：字段为 null，写盘校验仍通过。"""
        project_path = tmp_path / "projects" / "demo"
        _write_project_json(
            project_path,
            {
                "title": "项目",
                "content_mode": "narration",
                "overview": {},
                "characters": {"姜月茴": {}},
                "style": "古风",
                "style_description": "cinematic",
                "episodes": [
                    {"episode": 1, "title": "第一集", "script_file": "scripts/episode_1.json"},
                ],
            },
        )
        _write_script_plan_json(project_path, 1, [_script_plan_seg("E1S01", "原文", duration=4)])

        payload = await _materialized_script(project_path)

        assert payload["hook"] is None
        assert payload["next_episode_teaser"] is None

    async def test_generate_keeps_formal_entry_ids_and_episode(self, tmp_path):
        """正式剧本里的 segment_id 是写回的定位锚：编写第 10 集时条目 id 与集号原样保留。"""
        project_path = tmp_path / "projects" / "demo"
        _write_project_json(
            project_path,
            {
                "title": "项目",
                "content_mode": "narration",
                "overview": {},
                "characters": {"姜月茴": {}},
                "clues": {"玉佩": {}},
                "style": "古风",
                "style_description": "cinematic",
                "episodes": [{"episode": 10, "title": "第十集", "script_file": "scripts/episode_10.json"}],
            },
        )
        _write_script_plan_json(project_path, 10, [_script_plan_seg("E10S01", "原文", duration=4)])
        await _materialized_script(project_path, 10)

        fake = _fake_text_generator(
            json.dumps(_narration_visual_response(["E10S01"], title="第十集"), ensure_ascii=False)
        )
        generator = ScriptGenerator(project_path, generator=fake, config_resolver=_resolver())

        output = await generator.generate(10)

        payload = json.loads(output.read_text(encoding="utf-8"))
        assert output == project_path / "scripts" / "episode_10.json"
        assert payload["episode"] == 10
        assert payload["segments"][0]["segment_id"] == "E10S01"
        assert payload["segments"][0]["image_prompt"]["scene"] == "画面"

    async def test_generate_drama_prompt_authoring_passes_visual_schema(self, tmp_path):
        """drama prompt_authoring LLM 输出 schema 是 DramaVisualScript（仅 scene_id + 视觉字段，无非视觉字段）。"""
        from lib.script.script_models import DramaVisualScript

        project_path = tmp_path / "projects" / "demo"
        _write_drama_ledger_project(
            project_path,
            [{"episode": 1, "title": "第一集", "script_file": "scripts/episode_1.json"}],
            characters={"姜月茴": {}},
        )
        _write_drama_script_plan_json(project_path, 1, _drama_script_plan_content())
        await _materialized_script(project_path)

        fake = _fake_text_generator(json.dumps(_drama_visual_response(), ensure_ascii=False))
        generator = ScriptGenerator(project_path, generator=fake, config_resolver=_resolver())
        output = await generator.generate(1)

        schema = fake.requests[-1].response_schema
        assert schema is DramaVisualScript
        props = DramaVisualScript.model_json_schema()["$defs"]["DramaSceneVisual"]["properties"]
        assert "utterances" not in props
        assert "source_text" not in props
        assert "duration_seconds" not in props
        scene = json.loads(output.read_text(encoding="utf-8"))["scenes"][0]
        assert scene["source_text"] == "姜月茴缓步走进庭院，抬眼望来。"
        assert scene["utterances"][0]["text"] == "你来了。"
        assert scene["image_prompt"]["scene"] == "场景"

    async def test_generate_drama_prompt_authoring_appends_user_instructions(self, tmp_path):
        """generate 路径的 instructions 同样以中性「附加指令」分节追加到发给模型的 prompt 末尾。"""
        project_path = tmp_path / "projects" / "demo"
        _write_drama_ledger_project(
            project_path,
            [{"episode": 1, "title": "第一集", "script_file": "scripts/episode_1.json"}],
            characters={"姜月茴": {}},
        )
        _write_drama_script_plan_json(project_path, 1, _drama_script_plan_content())
        await _materialized_script(project_path)

        fake = _fake_text_generator(json.dumps(_drama_visual_response(), ensure_ascii=False))
        generator = ScriptGenerator(project_path, generator=fake, config_resolver=_resolver())
        await generator.generate(1, instructions="打斗场面多给全景")

        assert fake.requests[-1].prompt.endswith("# 附加指令\n打斗场面多给全景")

    async def test_generate_drama_prompt_authoring_rejects_mixed_scene_before_backend_call(self, tmp_path):
        """待编写分镜的台词混入旁白：发声准入在调用文本模型之前拒绝，正式剧本不动。"""
        project_path = tmp_path / "projects" / "demo"
        _write_drama_ledger_project(
            project_path,
            [{"episode": 1, "title": "第一集", "script_file": "scripts/episode_1.json"}],
            characters={"姜月茴": {}},
        )
        _write_drama_script_plan_json(project_path, 1, _drama_script_plan_content())
        await _materialized_script(project_path)
        script_path = project_path / "scripts" / "episode_1.json"
        script = json.loads(script_path.read_text(encoding="utf-8"))
        script["scenes"][0]["utterances"].append({"kind": "voiceover", "speaker": None, "text": "庭院里只剩风声。"})
        script["scenes"][0]["needs_replan"] = True
        _write_json(script_path, script)
        before = script_path.read_bytes()

        fake = _fake_text_generator(json.dumps(_drama_visual_response(), ensure_ascii=False))
        generator = ScriptGenerator(project_path, generator=fake, config_resolver=_resolver())

        with pytest.raises(SpeechAdmissionError) as exc_info:
            await generator.generate(1)

        admission = exc_info.value.admission
        assert admission.unit_id == "E1S01"
        assert admission.problems
        assert fake.requests == []
        assert script_path.read_bytes() == before

    async def test_generate_leaves_output_limit_to_text_generator(self, tmp_path):
        project_path = tmp_path / "projects" / "demo"
        _write_drama_ledger_project(
            project_path,
            [{"episode": 1, "title": "第一集", "script_file": "scripts/episode_1.json"}],
            characters={"姜月茴": {}},
        )
        _write_drama_script_plan_json(project_path, 1, _drama_script_plan_content())
        await _materialized_script(project_path)

        fake = _fake_text_generator(json.dumps({"foo": "bar"}))
        generator = ScriptGenerator(project_path, generator=fake, config_resolver=_resolver())
        with pytest.raises(ValueError, match="视觉层结构校验失败"):
            await generator.generate(1)

        assert fake.requests[-1].max_output_tokens is None

    async def test_generate_without_backend_raises(self, tmp_path):
        """未注入 backend 时调用 generate() 应抛 RuntimeError。"""
        project_path = tmp_path / "projects" / "demo"
        _write_json(project_path / "project.json", {"title": "项目"})
        _write(project_path / "drafts" / "episode_1" / "script_plan_segments.md", "content")

        generator = ScriptGenerator(project_path)
        with pytest.raises(RuntimeError, match="TextGenerator 未初始化"):
            await generator.generate(1)

    @pytest.mark.parametrize(
        "bad_filename",
        [
            "subdir/episode_1.json",
            "../etc/passwd",
            "/tmp/abs.json",
            "a\\b.json",
            "",
        ],
    )
    async def test_generate_rejects_non_basename_output_filename(self, tmp_path, bad_filename):
        """generate(output_filename=...) 的公开契约「只决定文件名,不接受目录」必须在入口兑现:
        save_script 咽喉的 _safe_subpath 能挡绝对路径与 path traversal,但子目录拼出的 realpath
        仍在 scripts/ 内,不挡;故公开 API 这层必须显式拒,让 docstring 不骗人。
        """
        project_path = tmp_path / "projects" / "demo"
        _write_json(project_path / "project.json", {"title": "项目"})

        fake = _fake_text_generator(json.dumps(_valid_narration_response(), ensure_ascii=False))
        generator = ScriptGenerator(project_path, generator=fake)
        with pytest.raises(ValueError, match="只接受纯文件名"):
            await generator.generate(1, output_filename=bad_filename)


def _finish_document(
    data: dict,
    *,
    episode: int,
    content_mode: str = "narration",
    generation_mode: str = "storyboard",
    title: str = "项目标题",
) -> dict:
    project = {
        "schema_version": CURRENT_SCHEMA_VERSION,
        "title": title,
        "content_mode": content_mode,
        "generation_mode": generation_mode,
        "episodes": [{"episode": 1, "title": "第一集", "script_file": "scripts/episode_1.json"}],
    }
    prepare_script_entries(data, project=project, episode=episode)
    return finish_script_document(data, project=project, episode=episode, generator="fake-text")


class TestScriptDocumentMetadataAndPrefix:
    """公开文档收口契约（``prepare_script_entries`` + ``finish_script_document``）：前缀改写、混合发声标重拆、元数据兜底。"""

    @pytest.mark.parametrize(
        ("content_mode", "generation_mode", "items_key", "id_field", "episode", "raw_ids", "expected_ids"),
        [
            ("drama", "storyboard", "scenes", "scene_id", 2, ["E1S01", "E1S04_2"], ["E2S01", "E2S04_2"]),
            ("narration", "storyboard", "segments", "segment_id", 3, ["E1S01", "E1S02_1"], ["E3S01", "E3S02_1"]),
            (
                "narration",
                "reference_video",
                "video_units",
                "unit_id",
                2,
                ["E1U01", "E1U02_1"],
                ["E2U01", "E2U02_1"],
            ),
            ("narration", "storyboard", "segments", "segment_id", 2, ["E2S01", "E2S02_3"], ["E2S01", "E2S02_3"]),
            ("narration", "storyboard", "segments", "segment_id", 2, ["G01", "scene_1"], ["G01", "scene_1"]),
        ],
        ids=["drama", "narration", "reference_video", "idempotent_prefix", "unknown_format_unchanged"],
    )
    def test_rewrites_episode_prefix_across_skeletons(
        self, content_mode, generation_mode, items_key, id_field, episode, raw_ids, expected_ids
    ) -> None:
        data = {items_key: [{id_field: raw_id, "other": "keep"} for raw_id in raw_ids]}
        out = _finish_document(data, episode=episode, content_mode=content_mode, generation_mode=generation_mode)
        assert [item[id_field] for item in out[items_key]] == expected_ids
        assert out[items_key][0]["other"] == "keep"

    @pytest.mark.parametrize("case", SPEECH_CONTRACT_CASES, ids=lambda case: case.route_id)
    def test_six_route_machine_candidates_preserve_mixed_speech_and_mark_replan(self, case: SpeechContractCase) -> None:
        original = case.unit()
        data = {case.kind: [case.unit()]}

        out = _finish_document(data, episode=1, content_mode=case.content_mode, generation_mode=case.generation_mode)

        assert out[case.kind][0]["needs_replan"] is True
        assert {key: value for key, value in out[case.kind][0].items() if key != "needs_replan"} == original

    @pytest.mark.parametrize("content_mode", ["drama", "narration"])
    def test_injects_content_mode_and_novel_and_strips_generation_mode(self, content_mode: str) -> None:
        items_key, id_field = ("scenes", "scene_id") if content_mode == "drama" else ("segments", "segment_id")
        data = {"title": "第一集", "generation_mode": "reference_video", items_key: [{id_field: "E1S01"}]}
        out = _finish_document(data, episode=1, content_mode=content_mode)
        assert out["content_mode"] == content_mode
        assert out["novel"] == {"title": "项目标题", "chapter": "第一集"}
        assert "generation_mode" not in out

    def test_keeps_complete_novel_and_reinjects_empty_or_partial_novel(self) -> None:
        from lib.script.script_models import DramaEpisodeScript, NarrationEpisodeScript

        complete = _finish_document(
            {
                "title": "第一集",
                "content_mode": "drama",
                "novel": {"title": "用户的小说", "chapter": "卷一·风起"},
                "scenes": [{"scene_id": "E1S01"}],
            },
            episode=1,
            content_mode="drama",
        )
        assert complete["novel"] == {"title": "用户的小说", "chapter": "卷一·风起"}

        partial = _finish_document(
            {"title": "第一集", "novel": {"title": "残缺标题", "chapter": ""}, "scenes": [{"scene_id": "E1S01"}]},
            episode=1,
            content_mode="drama",
        )
        assert partial["novel"] == {"title": "项目标题", "chapter": "第一集"}

        drama_dumped = DramaEpisodeScript.model_validate(
            {
                "title": "第一集",
                "scenes": [
                    {
                        "scene_id": "E1S01",
                        "characters_in_scene": ["A"],
                        "image_prompt": {
                            "scene": "s",
                            "composition": {"shot_type": "Medium Shot", "lighting": "l", "ambiance": "a"},
                        },
                        "video_prompt": {"action": "a", "camera_motion": "Static", "ambiance_audio": "x"},
                    }
                ],
            }
        ).model_dump()
        assert drama_dumped["novel"] == {"title": "", "chapter": ""}
        assert _finish_document(drama_dumped, episode=1, content_mode="drama")["novel"] == {
            "title": "项目标题",
            "chapter": "第一集",
        }

        narration_dumped = NarrationEpisodeScript.model_validate(
            {
                "title": "第一集",
                "segments": [
                    {
                        "segment_id": "E1S01",
                        "duration_seconds": 4,
                        "novel_text": "x",
                        "characters_in_segment": [],
                        "image_prompt": {
                            "scene": "s",
                            "composition": {"shot_type": "Medium Shot", "lighting": "l", "ambiance": "a"},
                        },
                        "video_prompt": {"action": "a", "camera_motion": "Static", "ambiance_audio": "x"},
                    }
                ],
            }
        ).model_dump()
        assert _finish_document(narration_dumped, episode=2, content_mode="narration")["novel"] == {
            "title": "项目标题",
            "chapter": "",
        }


_VEO = "gemini-vertex/veo-3.1-generate-001"


class TestPlanningVideoFacts:
    """剧本规划读取的视频请求事实：档位直接取事实，解析不出即带码抛出，无第二来源。"""

    def test_narrowed_tiers_are_the_planning_tiers(self):
        """规划档位就是事实收窄后的档位，不是型号声明的全集。"""
        facts = PlanningVideoFacts(
            by_bucket={"i2v": make_video_request_facts(supported_durations=(4, 6, 8), allowed_durations=(8,))},
        )
        assert facts.planning_durations("i2v") == [8]

    def test_an_endpoint_fixed_tier_borrows_the_planning_durations(self):
        """时长由端点固定的模型行不该把剧本规划也一并挡下（``docs/adr/0082``）。"""
        facts = PlanningVideoFacts(
            by_bucket={
                "i2v": make_video_request_facts(
                    provider_id="custom-3",
                    model_id="my-wan-workflow",
                    supported_durations=(),
                    allowed_durations=(),
                    duration_endpoint_fixed=True,
                )
            },
        )
        assert facts.planning_durations("i2v") == ENDPOINT_FIXED_PLANNING_DURATIONS

    @pytest.mark.parametrize(
        "code",
        ["video_supported_durations_missing", "video_supported_durations_invalid", "video_capability_unavailable"],
    )
    def test_a_failed_bucket_raises_the_same_code_as_execution(self, code):
        """解析不出的桶在需要成功事实的检查点带原问题码抛出，不退到全集或默认档位。"""
        facts = PlanningVideoFacts(by_bucket={"i2v": VideoRequestFactsFailure(code)})

        with pytest.raises(VideoRequestFactsError) as excinfo:
            facts.planning_durations("i2v")
        assert excinfo.value.code == code


@pytest.mark.parametrize(
    ("project", "bucket", "expected"),
    [
        pytest.param(
            {"video_backend": _VEO, "generation_mode": "storyboard", "model_settings": {_VEO: {"resolution": "1080p"}}},
            "i2v",
            [8],
            id="storyboard-veo-1080p",
        ),
        pytest.param(
            {"video_backend": _VEO, "generation_mode": "storyboard"},
            "i2v",
            [4, 6, 8],
            id="storyboard-veo-unset-resolution",
        ),
        pytest.param(
            {"video_provider_r2v": _VEO, "video_provider_i2v": _VEO, "generation_mode": "reference_video"},
            "r2v",
            [8],
            id="reference-veo-with-reference-images",
        ),
        pytest.param(
            {"video_provider_r2v": _VEO, "video_provider_i2v": _VEO, "generation_mode": "reference_video"},
            "i2v",
            [4, 6, 8],
            id="reference-veo-without-reference-images",
        ),
    ],
)
async def test_planning_and_execution_read_the_same_tiers_under_one_configuration(
    tmp_path, db_factory, project, bucket, expected
):
    """同一份配置下，ScriptGenerator 公开规划入口读到的档位与执行侧读到的档位一致。"""
    from lib.video_runtime.resolution import read_video_request_facts

    resolver = ConfigResolver(db_factory)
    route = "reference_video" if project["generation_mode"] == "reference_video" else "storyboard"
    project_path = tmp_path / "projects" / "demo"

    if route == "storyboard":
        _write_ad_project(project_path)
        payload = json.loads((project_path / "project.json").read_text(encoding="utf-8"))
        payload.update(project)
        _write_json(project_path / "project.json", payload)

        text_gen = _fake_text_generator("{}")
        generator = ScriptGenerator(project_path, generator=text_gen, config_resolver=resolver)
        with pytest.raises(AdScriptRejected):
            await generator.generate(1)
        schema = text_gen.requests[0].response_schema.model_json_schema()
        shot_defs = [
            defn["properties"]["duration_seconds"]
            for defn in schema.get("$defs", {}).values()
            if isinstance(defn, dict) and "duration_seconds" in defn.get("properties", {})
        ]
        assert len(shot_defs) == 1
        duration_prop = shot_defs[0]
        planning_tiers = list(duration_prop["enum"]) if "enum" in duration_prop else [duration_prop["const"]]
    else:
        characters: dict[str, dict[str, str]] = {"主角": {"description": "d"}}
        if bucket == "r2v":
            sheet = project_path / "characters" / "主角.png"
            sheet.parent.mkdir(parents=True, exist_ok=True)
            sheet.write_bytes(b"png")
            characters["主角"]["character_sheet"] = "characters/主角.png"
        _write_project_json(
            project_path,
            {
                "title": "项目",
                "content_mode": "narration",
                "characters": characters,
                "episodes": [{"episode": 1, "title": "第一集", "script_file": "scripts/episode_1.json"}],
                **project,
            },
        )
        unit_text = "@[主角] 转身" if bucket == "r2v" else "空镜"
        plan_path = project_path / "drafts" / "episode_1" / "script_plan_reference_units.json"
        _write(plan_path, json.dumps({"units": [{"unit_id": "E1U01", "text": unit_text, "duration_seconds": 5}]}))
        _activate_project_artifacts(project_path, 1)

        generator = ScriptGenerator(project_path, config_resolver=resolver)
        with pytest.raises(UnitDurationOffTier) as exc_info:
            await _materialize(generator, 1)
        planning_tiers = list(exc_info.value.tiers)

    executed = await read_video_request_facts(project, route=route, generation_type=bucket, resolver=resolver)

    assert isinstance(executed, VideoRequestFacts)
    assert planning_tiers == expected == list(executed.allowed_durations)


_KIND_TO_MODES: dict[str, tuple[str, str | None]] = {
    "segments": ("narration", None),
    "scenes": ("drama", None),
    "shots": ("ad", None),
    "video_units": ("narration", "reference_video"),
}


class TestScriptGeneratorSkeletonExhaustiveness:
    """穷尽性断言：骨架收口与脏数据时长兜底覆盖 SKELETONS 全部键。"""

    def test_item_fallback_duration_covers_every_skeleton_kind(self):
        from lib.script.script_skeleton import SKELETONS

        for kind in SKELETONS:
            assert isinstance(item_duration(kind, {}), int)

    @pytest.mark.parametrize("kind", list(_KIND_TO_MODES))
    def test_finish_document_handles_every_skeleton_kind(self, kind: str):
        from lib.script.script_skeleton import SKELETONS

        assert set(_KIND_TO_MODES) == set(SKELETONS)

        content_mode, gen_mode = _KIND_TO_MODES[kind]
        id_field = SKELETONS[kind].id_field
        out = _finish_document(
            {kind: [{id_field: "E1S01"}]},
            episode=2,
            content_mode=content_mode,
            generation_mode=gen_mode or "storyboard",
        )

        assert out[kind][0][id_field] == "E2S01"
        assert "duration_seconds" not in out

    def test_finish_document_survives_dirty_degraded_items_and_non_list(self):
        out = _finish_document(
            {
                "segments": [
                    {"segment_id": "E1S01", "duration_seconds": 5},
                    "junk_not_a_dict",
                    {"segment_id": "E1S02"},
                    {"segment_id": "E1S03", "duration_seconds": None},
                    {"segment_id": "E1S04", "duration_seconds": -5},
                ]
            },
            episode=2,
            content_mode="narration",
        )
        assert out["segments"][0]["segment_id"] == "E2S01"
        assert out["segments"][1] == "junk_not_a_dict"
        assert out["segments"][2]["segment_id"] == "E2S02"
        assert out["segments"][4]["segment_id"] == "E2S04"

        non_list = _finish_document({"segments": 123}, episode=1, content_mode="narration")
        assert non_list["segments"] == 123
        assert non_list["episode"] == 1


def _script_plan_seg(
    segment_id: str,
    novel_text: str,
    *,
    duration: int = 4,
    brk: bool = False,
    characters: list[str] | None = None,
    scenes: list[str] | None = None,
    props: list[str] | None = None,
) -> dict:
    return {
        "segment_id": segment_id,
        "novel_text": novel_text,
        "duration_seconds": duration,
        "segment_break": brk,
        "characters_in_segment": characters or [],
        "scenes": scenes or [],
        "props": props or [],
    }


def _visual_seg(segment_id: str, *, scene: str = "画面", action: str = "动作") -> dict:
    return {
        "segment_id": segment_id,
        "image_prompt": {
            "scene": scene,
            "composition": {"shot_type": "Medium Shot", "lighting": "暖光", "ambiance": "薄雾"},
        },
        "video_prompt": {"action": action, "camera_motion": "Static", "ambiance_audio": "风声", "dialogue": []},
    }


def _write_script_plan_json(project_path: Path, episode: int, segments: list[dict], *, register: bool = True) -> None:
    """写 narration script_plan 结构化中间文件 script_plan_segments.json，并按生产口径登记进产物清单。"""
    path = project_path / "drafts" / f"episode_{episode}" / "script_plan_segments.json"
    _write(path, json.dumps({"episode": episode, "segments": segments}, ensure_ascii=False))
    if register:
        _activate_project_artifacts(project_path, episode)


def _write_drama_script_plan_json(project_path: Path, episode: int, content: dict, *, register: bool = True) -> None:
    """写 drama script_plan 结构化中间文件 script_plan_normalized_script.json，并登记进产物清单。"""
    _write_json(project_path / "drafts" / f"episode_{episode}" / "script_plan_normalized_script.json", content)
    if register:
        _activate_project_artifacts(project_path, episode)


def _narration_visual_response(segment_ids: list[str], *, title: str = "第一集") -> dict:
    """prompt_authoring 视觉层 LLM 响应（NarrationVisualEpisodeScript 形态）。"""
    return {"title": title, "segments": [_visual_seg(sid) for sid in segment_ids]}


def _resolver() -> ConfigResolver:
    return cast(ConfigResolver, FakeConfigResolver())


async def _materialized_script(project_path: Path, episode: int = 1) -> dict:
    """按内容确认的转换口径把已登记的脚本规划整份转为正式剧本（条目带待编写标记），返回落盘的剧本。"""
    await _materialize(ScriptGenerator(project_path, config_resolver=_resolver()), episode)
    return json.loads((project_path / "scripts" / f"episode_{episode}.json").read_text(encoding="utf-8"))


async def _materialize(generator: ScriptGenerator, episode: int = 1) -> None:
    plan_path = script_plan_path(generator.project_path, generator.project_json, episode)
    assert plan_path is not None
    plan_revision = content_fingerprint(plan_path)
    assert plan_revision is not None
    await generator.materialize_script_plan(
        episode,
        expected_plan_revision=plan_revision,
        expected_script_fingerprint=content_fingerprint(generator.project_path / "scripts" / f"episode_{episode}.json"),
        project_update=lambda _project: None,
    )


class TestMergeVisualLayer:
    """视觉层按条目 id 写回正式剧本条目：只覆盖 image_prompt / video_prompt，其余字段逐字保留。"""

    @staticmethod
    async def _seed_narration(tmp_path: Path, segments: list[dict]) -> Path:
        project_path = tmp_path / "projects" / "demo"
        _write_project_json(
            project_path,
            {
                "title": "项目",
                "content_mode": "narration",
                "overview": {},
                "characters": {},
                "style": "古风",
                "style_description": "cinematic",
            },
        )
        _write_script_plan_json(project_path, 1, segments)
        await _materialized_script(project_path)
        return project_path

    async def test_content_fields_and_user_note_pass_through_and_align_by_id(self, tmp_path, video_request_facts):
        """内容字段与用户备注逐字保留；LLM 视觉层乱序也按 segment_id 对齐，顺序随正式剧本。"""
        project_path = await self._seed_narration(
            tmp_path,
            [
                _script_plan_seg("E1S01", "原文甲。", duration=6, brk=True),
                _script_plan_seg("E1S02", "原文乙！", duration=4),
            ],
        )
        script_path = project_path / "scripts" / "episode_1.json"
        script = json.loads(script_path.read_text(encoding="utf-8"))
        script["segments"][0]["note"] = "用户备注"
        _write_json(script_path, script)

        visual_response = {
            "title": "第一集",
            "segments": [_visual_seg("E1S02", scene="乙画面"), _visual_seg("E1S01", scene="甲画面")],
        }
        generator = ScriptGenerator(
            project_path,
            generator=_fake_text_generator(json.dumps(visual_response, ensure_ascii=False)),
            config_resolver=_resolver(),
        )
        output = await generator.generate(1)
        merged = json.loads(output.read_text(encoding="utf-8"))["segments"]

        assert [s["segment_id"] for s in merged] == ["E1S01", "E1S02"]
        assert merged[0]["novel_text"] == "原文甲。"
        assert merged[0]["duration_seconds"] == 6
        assert merged[0]["segment_break"] is True
        assert merged[0]["note"] == "用户备注"
        assert merged[0]["image_prompt"]["scene"] == "甲画面"
        assert merged[0]["video_prompt"]["action"] == "动作"
        assert merged[1]["novel_text"] == "原文乙！"
        assert merged[1]["image_prompt"]["scene"] == "乙画面"

    @pytest.mark.parametrize(
        ("entry_ids", "returned_ids", "expected_id"),
        [
            (["E1S01", "E1S02"], ["E1S01"], "E1S02"),
            (["E1S01"], ["E1S01", "E1S02"], "E1S02"),
            (["E1S01"], ["E1S01", "E1S01"], "E1S01"),
        ],
        ids=["missing_visual", "extra_visual_outside_targets", "duplicate_visual"],
    )
    async def test_visual_layer_id_mismatch_raises(
        self, tmp_path, video_request_facts, entry_ids: list[str], returned_ids: list[str], expected_id: str
    ):
        project_path = await self._seed_narration(
            tmp_path,
            [_script_plan_seg("E1S01", "甲"), _script_plan_seg("E1S02", "乙")],
        )
        response = {"title": "第一集", "segments": [_visual_seg(sid) for sid in returned_ids]}
        generator = ScriptGenerator(
            project_path,
            generator=_fake_text_generator(json.dumps(response, ensure_ascii=False)),
            config_resolver=_resolver(),
        )
        with pytest.raises(ValueError, match=expected_id):
            await generator.generate(1, entry_ids=entry_ids, rewrite=True)


class TestLoadNarrationScriptPlan:
    """narration script_plan_segments.json 经内容确认转换入口的读取与校验。"""

    @staticmethod
    def _narration_project(tmp_path: Path) -> Path:
        project_path = tmp_path / "projects" / "demo"
        _write_project_json(
            project_path,
            {
                "title": "项目",
                "content_mode": "narration",
                "episodes": [
                    {"episode": n, "title": f"第{n}集", "script_file": f"scripts/episode_{n}.json"} for n in (1, 2)
                ],
            },
        )
        return project_path

    async def test_materializes_structured_segments_verbatim_including_empty_asset_arrays(
        self, tmp_path, video_request_facts
    ):
        project_path = self._narration_project(tmp_path)
        _write_script_plan_json(
            project_path,
            1,
            [
                _script_plan_seg(
                    "E1S01", "第一段原文，逐字保留。", duration=6, brk=True, characters=[], scenes=[], props=[]
                ),
                _script_plan_seg("E1S02", "第二段原文！"),
            ],
        )
        payload = await _materialized_script(project_path, 1)
        segments = payload["segments"]
        assert [s["segment_id"] for s in segments] == ["E1S01", "E1S02"]
        assert segments[0]["novel_text"] == "第一段原文，逐字保留。"
        assert segments[0]["duration_seconds"] == 6
        assert segments[0]["segment_break"] is True
        assert segments[0]["characters_in_segment"] == []

    @pytest.mark.parametrize(
        ("write_legacy_md", "expected_match"),
        [
            (False, re.escape("script_plan_segments.json")),
            (True, "generate_script_plan"),
        ],
        ids=["missing_json", "legacy_md_only_prompts_rerun"],
    )
    async def test_missing_structured_plan_raises(
        self, tmp_path, video_request_facts, write_legacy_md: bool, expected_match: str
    ):
        project_path = self._narration_project(tmp_path)
        if write_legacy_md:
            _write(project_path / "drafts" / "episode_1" / "script_plan_segments.md", "| 片段 | 原文 |\n| G01 | 旧表 |")
        generator = ScriptGenerator(project_path, config_resolver=_resolver())
        with pytest.raises(FileNotFoundError, match=expected_match):
            await generator.materialize_script_plan(
                1,
                expected_plan_revision="sha256-v1:" + "0" * 64,
                expected_script_fingerprint=None,
                project_update=lambda _p: None,
            )

    @pytest.mark.parametrize(
        ("episode", "raw_payload", "expected_match"),
        [
            pytest.param(1, "{not json", r"script_plan_segments\.json 解析失败", id="malformed_json"),
            pytest.param(
                1,
                {"segments": [{"segment_id": "E1S01", "duration_seconds": 4}]},
                r"script_plan_segments\.json 结构校验失败",
                id="missing_novel_text",
            ),
            pytest.param(
                1,
                {"segments": [_script_plan_seg("E1S01", "甲"), _script_plan_seg("E1S01", "乙")]},
                r"segment_id 重复",
                id="duplicate_segment_id",
            ),
            pytest.param(
                2,
                {"segments": [_script_plan_seg("E1S02", "甲"), _script_plan_seg("E2S02", "乙")]},
                r"segment_id 改写到 episode=2 后重复",
                id="post_rewrite_collision",
            ),
            pytest.param(
                1,
                {"segments": [_script_plan_seg("E1S01", "甲", duration=5)]},
                "duration",
                id="duration_outside_supported",
            ),
            pytest.param(1, {"segments": []}, r"script_plan_segments\.json segments 为空", id="empty_segments"),
            pytest.param(
                1,
                {"segments": [{"segment_id": "E1S01", "novel_text": "甲", "duration_seconds": 4}]},
                r"script_plan_segments\.json 结构校验失败",
                id="missing_asset_arrays",
            ),
        ],
    )
    async def test_invalid_narration_plan_raises(
        self, tmp_path, video_request_facts, episode: int, raw_payload: str | dict, expected_match: str
    ):
        project_path = self._narration_project(tmp_path)
        plan_file = project_path / "drafts" / f"episode_{episode}" / "script_plan_segments.json"
        if isinstance(raw_payload, str):
            _write(plan_file, raw_payload)
            _activate_project_artifacts(project_path, episode)
        else:
            _write(plan_file, json.dumps(raw_payload, ensure_ascii=False))
            _activate_project_artifacts(project_path, episode)
        generator = ScriptGenerator(project_path, config_resolver=_resolver())
        with pytest.raises(ValueError, match=expected_match):
            await _materialize(generator, episode)


class TestLoadReferenceScriptPlan:
    """reference_video script_plan_reference_units.json 经内容确认转换入口的读取、校验与收编迁移。"""

    @staticmethod
    def _reference_project(tmp_path: Path) -> Path:
        project_path = tmp_path / "projects" / "demo"
        _write_project_json(
            project_path,
            {
                "title": "项目",
                "content_mode": "narration",
                "generation_mode": "reference_video",
                "episodes": [
                    {"episode": n, "title": f"第{n}集", "script_file": f"scripts/episode_{n}.json"} for n in (1, 2)
                ],
            },
        )
        return project_path

    @staticmethod
    def _write_plan(project_path: Path, episode: int, payload: dict) -> Path:
        path = project_path / "drafts" / f"episode_{episode}" / "script_plan_reference_units.json"
        _write(path, json.dumps(payload, ensure_ascii=False))
        _activate_project_artifacts(project_path, episode)
        return path

    @staticmethod
    def _unit(unit_id: str, *, duration: int = 6) -> dict:
        return {"unit_id": unit_id, "text": "甲走进屋子", "duration_seconds": duration}

    async def test_materializes_structured_units_verbatim(self, tmp_path, video_request_facts):
        project_path = self._reference_project(tmp_path)
        self._write_plan(project_path, 1, {"units": [self._unit("E1U01"), self._unit("E1U02", duration=8)]})
        payload = await _materialized_script(project_path, 1)
        assert [u["duration_seconds"] for u in payload["video_units"]] == [6, 8]

    @pytest.mark.parametrize(
        ("episode", "units", "expected_match"),
        [
            (
                1,
                [
                    {"unit_id": "E1U01", "text": "甲", "duration_seconds": 6},
                    {"unit_id": "E1U01", "text": "甲", "duration_seconds": 6},
                ],
                r"unit_id 重复",
            ),
            (
                2,
                [
                    {"unit_id": "E1U01", "text": "甲", "duration_seconds": 6},
                    {"unit_id": "E2U01", "text": "甲", "duration_seconds": 6},
                ],
                r"unit_id 改写到 episode=2 后重复",
            ),
            (1, [], r"script_plan_reference_units\.json units 为空"),
        ],
        ids=["duplicate_unit_id", "post_rewrite_collision", "empty_units"],
    )
    async def test_invalid_reference_plan_raises(
        self, tmp_path, video_request_facts, episode: int, units: list[dict], expected_match: str
    ):
        project_path = self._reference_project(tmp_path)
        self._write_plan(project_path, episode, {"units": units})
        with pytest.raises(ValueError, match=expected_match):
            await _materialize(ScriptGenerator(project_path, config_resolver=_resolver()), episode)

    async def test_strips_retired_duration_override_marker_and_persists_idempotently(
        self, tmp_path, video_request_facts
    ):
        """存量草稿的退役 ``duration_override`` 标记被剥掉并就地回写；二次转换不再改动文件。"""
        from lib.script.script_review import ScriptPlanWriteConflict

        project_path = self._reference_project(tmp_path)
        plan_path = self._write_plan(
            project_path,
            1,
            {
                "units": [
                    {
                        "unit_id": "E1U01",
                        "text": "甲起身\n甲出门",
                        "duration_seconds": 4,
                        "duration_override": True,
                    }
                ]
            },
        )
        with pytest.raises(ScriptPlanWriteConflict):
            await _materialize(ScriptGenerator(project_path, config_resolver=_resolver()), 1)

        on_disk = json.loads(plan_path.read_text(encoding="utf-8"))
        assert on_disk["units"][0]["duration_seconds"] == 4
        assert on_disk["units"][0]["text"] == "甲起身\n甲出门"
        assert "duration_override" not in on_disk["units"][0]

        before_second_load = plan_path.read_bytes()
        await _materialize(ScriptGenerator(project_path, config_resolver=_resolver()), 1)
        assert plan_path.read_bytes() == before_second_load

    async def test_migration_clamps_sum_to_supported_slot(self, tmp_path, video_request_facts, caplog):
        """既有时长落在档位之外 → 按容量语义取档后落盘（此处 7 → 8），并记 warning。"""
        from lib.script.script_review import ScriptPlanWriteConflict

        project_path = self._reference_project(tmp_path)
        plan_path = self._write_plan(
            project_path,
            1,
            {
                "units": [
                    {
                        "unit_id": "E1U01",
                        "text": "甲起身\n甲出门",
                        "duration_seconds": 7,
                        "duration_override": True,
                    }
                ]
            },
        )
        with caplog.at_level(logging.WARNING), pytest.raises(ScriptPlanWriteConflict):
            await _materialize(ScriptGenerator(project_path, config_resolver=_resolver()), 1)

        assert any("时长收编迁移" in r.message for r in caplog.records)
        on_disk = json.loads(plan_path.read_text(encoding="utf-8"))
        assert on_disk["units"][0]["duration_seconds"] == 8
        assert "duration_override" not in on_disk["units"][0]


def _write_ad_project(project_path: Path, *, generation_mode: str = "storyboard", products: dict | None = None):
    payload = {
        "schema_version": CURRENT_SCHEMA_VERSION,
        "title": "速干杯",
        "content_mode": "ad",
        "generation_mode": generation_mode,
        "target_duration": 30,
        "brief": "突出速干卖点",
        "overview": {"synopsis": "带货短片"},
        "characters": {"小美": {"description": "白领"}},
        "scenes": {},
        "props": {},
        "products": products
        if products is not None
        else {"速干杯": {"description": "随行杯", "selling_points": ["30 秒速干"]}},
        "style": "实拍",
        "style_description": "真实质感",
        "aspect_ratio": "9:16",
        "episodes": [{"episode": 1, "title": "", "script_file": "scripts/episode_1.json"}],
    }
    _write_json(project_path / "project.json", payload)


def _ad_shot(shot_id: str, *, duration: int = 4, section: str = "hook", voiceover: str = "口播") -> dict:
    return {
        "shot_id": shot_id,
        "section": section,
        "duration_seconds": duration,
        "voiceover_text": voiceover,
        "characters_in_shot": [],
        "scenes": [],
        "props": [],
        "products_in_shot": ["速干杯"],
        "image_prompt": {
            "scene": "速干杯特写" * 10,
            "composition": {"shot_type": "Close-up", "lighting": "柔和顶光", "ambiance": "清爽"},
        },
        "video_prompt": {
            "action": "水珠从杯壁滑落，杯身迅速恢复干爽" * 2,
            "camera_motion": "Static",
            "ambiance_audio": "水声",
            "dialogue": [],
        },
    }


class TestAdScriptGeneration:
    async def test_build_prompt_without_script_plan_uses_brief_and_products(self, tmp_path, video_request_facts):
        """ad 一键生成不走 script_plan 中间文件：prompt 直接来自 brief + 商品信息 + 配比表。"""
        project_path = tmp_path / "projects" / "demo"
        _write_ad_project(project_path)

        generator = ScriptGenerator(project_path)
        prompt = await generator.build_prompt(1)

        assert "突出速干卖点" in prompt
        assert "速干杯" in prompt

    async def test_build_prompt_reference_path_uses_free_duration(self, tmp_path, video_request_facts):
        """ad + reference_video：直接输出统一引用语法 video_units，不持久化旧镜头字段。"""
        project_path = tmp_path / "projects" / "demo"
        _write_ad_project(project_path, generation_mode="reference_video")

        generator = ScriptGenerator(project_path)
        prompt = await generator.build_prompt(1)

        assert "突出速干卖点" in prompt
        assert "速干杯" in prompt
        assert "video unit" in prompt
        assert "不要输出 shots、section、shot_id" in prompt
        assert "@[名称]" in prompt

    async def test_build_prompt_uses_project_source_language(self, tmp_path, video_request_facts):
        """ad prompt 的口播语速折算与输出语言须取项目 source_language（与 drama/narration 同口径），非中文项目不得回落中文/zh 语速。"""
        project_path = tmp_path / "projects" / "demo"
        _write_ad_project(project_path)
        project_json_path = project_path / "project.json"
        payload = json.loads(project_json_path.read_text(encoding="utf-8"))
        payload["source_language"] = "en"
        _write_json(project_json_path, payload)

        generator = ScriptGenerator(project_path)
        prompt = await generator.build_prompt(1)

        assert "所有字符串值必须使用 en" in prompt
        assert "所有字符串值必须使用 中文" not in prompt

    async def test_build_prompt_uses_project_speech_rate_override(self, tmp_path, video_request_facts):
        """project.json 顶层 speech_rate_units_per_second 须经真相源顶掉语言默认，落到 ad prompt 的口播折算。"""
        project_path = tmp_path / "projects" / "demo"
        _write_ad_project(project_path)
        project_json_path = project_path / "project.json"
        payload = json.loads(project_json_path.read_text(encoding="utf-8"))
        payload["speech_rate_units_per_second"] = 7.5
        _write_json(project_json_path, payload)

        generator = ScriptGenerator(project_path)
        prompt = await generator.build_prompt(1)

        assert "口播长度按约 7.5 字/秒折算" in prompt

    @pytest.mark.parametrize("generation_mode", ["storyboard", "reference_video"])
    async def test_build_prompt_ends_with_optional_instructions_section(
        self, tmp_path, generation_mode, video_request_facts
    ):
        project_path = tmp_path / "projects" / "demo"
        _write_ad_project(project_path, generation_mode=generation_mode)
        generator = ScriptGenerator(project_path)

        plain = await generator.build_prompt(1)
        prompt = await generator.build_prompt(1, instructions="结尾给商品特写")

        assert "# 附加指令" not in plain
        assert prompt.endswith("\n\n# 附加指令\n结尾给商品特写")
        assert "\n\n\n# 附加指令" not in prompt

    async def test_build_prompt_tolerates_null_project_fields(self, tmp_path, video_request_facts):
        """project.json 手工编辑后字段显式为 null：prompt 构建按空值归一化，不抛 AttributeError。"""
        project_path = tmp_path / "projects" / "demo"
        _write_project_json(
            project_path,
            {
                "title": "速干杯",
                "content_mode": "ad",
                "generation_mode": "storyboard",
                "target_duration": 30,
                "brief": None,
                "overview": None,
                "characters": None,
                "scenes": None,
                "props": None,
                "products": None,
                "style": None,
                "style_description": None,
                "aspect_ratio": "9:16",
                "episodes": [{"episode": 1, "title": "", "script_file": "scripts/episode_1.json"}],
            },
        )

        generator = ScriptGenerator(project_path)
        prompt = await generator.build_prompt(1)

        assert isinstance(prompt, str)
        assert prompt

    async def test_generate_writes_ad_script_with_metadata(self, tmp_path, video_request_facts):
        """generate 写盘 ad 剧本：shots 骨架、content_mode=ad。"""
        project_path = tmp_path / "projects" / "demo"
        _write_ad_project(project_path)

        response = {
            "title": "速干杯短片",
            "shots": [
                _ad_shot("E1S01", duration=4, section="hook", voiceover="还在等杯子干？"),
                _ad_shot("E1S02", duration=6, section="demo", voiceover="30 秒，倒扣即干。"),
            ],
        }
        fake = _fake_text_generator(json.dumps(response, ensure_ascii=False))
        generator = ScriptGenerator(project_path, generator=fake)

        output_path = await generator.generate(1)

        saved = json.loads(output_path.read_text(encoding="utf-8"))
        assert saved["content_mode"] == "ad"
        assert saved["episode"] == 1
        assert [s["shot_id"] for s in saved["shots"]] == ["E1S01", "E1S02"]
        assert saved["shots"][0]["voiceover_text"] == "还在等杯子干？"

    async def test_generate_ad_storyboard_passes_enum_schema(self, tmp_path, video_request_facts):
        """ad + storyboard：response_schema 是 AdEpisodeScript 的 duration 枚举子类。"""
        from lib.script.script_models import AdEpisodeScript

        project_path = tmp_path / "projects" / "demo"
        _write_ad_project(project_path)
        fake = _fake_text_generator(json.dumps({"foo": "bar"}))
        generator = ScriptGenerator(project_path, generator=fake)

        with pytest.raises(AdScriptRejected):
            await generator.generate(1)

        schema = fake.requests[-1].response_schema
        assert isinstance(schema, type)
        assert issubclass(schema, AdEpisodeScript)
        duration_enums = [
            props["duration_seconds"].get("enum")
            for props in (d.get("properties", {}) for d in schema.model_json_schema().get("$defs", {}).values())
            if "duration_seconds" in props
        ]
        assert [4, 6, 8] in duration_enums

    async def test_generate_ad_reference_passes_free_range_schema(self, tmp_path, video_request_facts):
        """ad + reference_video：response_schema 只含 unit 时长与统一引用语法正文。"""
        from lib.script.script_models import AdReferenceFlatScript

        project_path = tmp_path / "projects" / "demo"
        _write_ad_project(project_path, generation_mode="reference_video")
        fake = _fake_text_generator(json.dumps({"foo": "bar"}))
        generator = ScriptGenerator(project_path, generator=fake)

        with pytest.raises(ValueError, match="广告参考剧本结构校验失败"):
            await generator.generate(1)

        schema = fake.requests[-1].response_schema
        assert schema is AdReferenceFlatScript
        field_schemas = [
            props["duration_seconds"]
            for props in (d.get("properties", {}) for d in schema.model_json_schema().get("$defs", {}).values())
            if "duration_seconds" in props
        ]
        assert any(fs.get("minimum") == 1 and fs.get("maximum") == 300 and "enum" not in fs for fs in field_schemas)

    async def test_generate_rewrites_wrong_episode_prefix_on_shot_ids(self, tmp_path, video_request_facts):
        """LLM 写错集号前缀时兜底改写为 E1（ad 恒单集）。"""
        project_path = tmp_path / "projects" / "demo"
        _write_ad_project(project_path)
        response = {
            "title": "速干杯短片",
            "shots": [_ad_shot("E3S01", duration=4)],
        }
        fake = _fake_text_generator(json.dumps(response, ensure_ascii=False))
        generator = ScriptGenerator(project_path, generator=fake)

        output_path = await generator.generate(1)
        saved = json.loads(output_path.read_text(encoding="utf-8"))
        assert saved["shots"][0]["shot_id"] == "E1S01"


class TestAdParseResponseDriftRecovery:
    """代理网关不执行约束解码时的输出容错：枚举风格漂移归一 + dialogue null 归一 + title 缺失兜底。"""

    @staticmethod
    def _drifted_shot(shot_id: str, shot_type: str, camera_motion: str) -> dict:
        return {
            "shot_id": shot_id,
            "section": "hook",
            "duration_seconds": 4,
            "voiceover_text": "开场口播",
            "image_prompt": {
                "scene": "老伴在广场中央起舞" * 5,
                "composition": {"shot_type": shot_type, "lighting": "夕阳侧光", "ambiance": "人群环绕"},
            },
            "video_prompt": {
                "action": "旋转舞动，灯光洒在广场上" * 2,
                "camera_motion": camera_motion,
                "ambiance_audio": "广场音乐",
                "dialogue": None,
            },
        }

    async def test_generate_recovers_drifted_payload_without_title(self, tmp_path, video_request_facts):
        project_path = tmp_path / "projects" / "demo"
        _write_ad_project(project_path)
        llm_response = json.dumps(
            {
                "shots": [
                    self._drifted_shot("E1S01", "MEDIUM_SHOT", "ZOOM_OUT"),
                    self._drifted_shot("E1S02", "wide_shot", "dolly_in"),
                ]
            },
            ensure_ascii=False,
        )
        generator = ScriptGenerator(project_path, generator=_fake_text_generator(llm_response))

        output_path = await generator.generate(1)
        saved = json.loads(output_path.read_text(encoding="utf-8"))

        assert saved["title"] == ""
        first, second = saved["shots"]
        assert first["image_prompt"]["composition"]["shot_type"] == "Medium Shot"
        assert first["video_prompt"]["camera_motion"] == "Zoom Out"
        assert first["video_prompt"]["dialogue"] == []
        assert second["image_prompt"]["composition"]["shot_type"] == "Medium Shot"
        assert second["video_prompt"]["camera_motion"] == "Static"


class TestAdQualityProbe:
    """ad 质量与时长偏差探针：仅日志 WARN，不阻断落盘。"""

    async def test_drift_above_threshold_warns_without_blocking_save(self, tmp_path, video_request_facts, caplog):
        project_path = tmp_path / "projects" / "demo"
        _write_ad_project(project_path)
        response = {"title": "短片", "shots": [_ad_shot("E1S01", duration=4)]}
        generator = ScriptGenerator(
            project_path, generator=_fake_text_generator(json.dumps(response, ensure_ascii=False))
        )

        with caplog.at_level("WARNING", logger="lib.script.script_generator"):
            output_path = await generator.generate(1)

        assert output_path.exists()
        assert any("target_duration drift" in r.message for r in caplog.records)

    async def test_drift_within_threshold_stays_silent(self, tmp_path, video_request_facts, caplog):
        project_path = tmp_path / "projects" / "demo"
        _write_ad_project(project_path)
        shots = [_ad_shot(f"E1S{i:02d}", duration=d) for i, d in enumerate([4, 6, 6, 6, 4, 6], start=1)]
        response = {"title": "短片", "shots": shots}
        generator = ScriptGenerator(
            project_path, generator=_fake_text_generator(json.dumps(response, ensure_ascii=False))
        )

        with caplog.at_level("WARNING", logger="lib.script.script_generator"):
            await generator.generate(1)

        assert not any("target_duration drift" in r.message for r in caplog.records)

    async def test_short_prompt_probe_warns_with_shot_id(self, tmp_path, video_request_facts, caplog):
        project_path = tmp_path / "projects" / "demo"
        _write_ad_project(project_path)
        shot = _ad_shot("E1S01", duration=4)
        shot["image_prompt"]["scene"] = "短"
        response = {"title": "短片", "shots": [shot]}
        generator = ScriptGenerator(
            project_path, generator=_fake_text_generator(json.dumps(response, ensure_ascii=False))
        )

        with caplog.at_level("WARNING", logger="lib.script.script_generator"):
            await generator.generate(1)

        assert any("quality probe" in r.message and "E1S01" in r.message for r in caplog.records)


class TestAdAspectRatioFallback:
    async def test_ad_without_aspect_ratio_falls_back_to_portrait(self, tmp_path, video_request_facts):
        """ad 项目缺 aspect_ratio 时回退 9:16 竖屏（与创建向导默认一致）。"""
        project_path = tmp_path / "projects" / "demo"
        _write_ad_project(project_path)
        project_file = project_path / "project.json"
        payload = json.loads(project_file.read_text(encoding="utf-8"))
        del payload["aspect_ratio"]
        _write_json(project_file, payload)

        prompt = await ScriptGenerator(project_path).build_prompt(1)
        assert "9:16" in prompt


class TestAdReferenceSkeletonUnity:
    """ad + reference_video 生成自包含 video_units 且不携带生成模式标记。"""

    async def test_generate_ad_reference_script_carries_no_generation_mode(self, tmp_path):
        project_path = tmp_path / "projects" / "demo"
        _write_ad_project(project_path, generation_mode="reference_video")
        response = {
            "title": "速干杯短片",
            "units": [
                {"duration_seconds": 7, "text": "镜头1：@[速干杯] 表面的水珠迅速滑落"},
                {"duration_seconds": 5, "text": "镜头1：@[小美] 举起 @[速干杯]\n@[小美]：{现在就试试。}"},
            ],
        }
        fake = _fake_text_generator(json.dumps(response, ensure_ascii=False))
        generator = ScriptGenerator(project_path, generator=fake)

        output_path = await generator.generate(1)
        saved = json.loads(output_path.read_text(encoding="utf-8"))

        assert "generation_mode" not in saved
        assert saved["content_mode"] == "ad"
        assert "shots" not in saved
        assert "reference_units" not in saved
        assert [unit["unit_id"] for unit in saved["video_units"]] == ["E1U1", "E1U2"]
        assert "references" not in saved["video_units"][0]
        assert "@[速干杯]" in saved["video_units"][0]["text"]

    async def test_generate_ad_reference_preserves_mixed_speech_and_marks_replan(self, tmp_path):
        project_path = tmp_path / "projects" / "demo"
        _write_ad_project(project_path, generation_mode="reference_video")
        text = "镜头1：@[小美] 举起 @[速干杯]\n@[小美]：{试试这一杯。}\n{旁白补充卖点。}"
        fake = _fake_text_generator(
            json.dumps({"title": "混合发声", "units": [{"duration_seconds": 8, "text": text}]}, ensure_ascii=False)
        )
        generator = ScriptGenerator(project_path, generator=fake)

        output_path = await generator.generate(1)
        unit = json.loads(output_path.read_text(encoding="utf-8"))["video_units"][0]

        assert unit["needs_replan"] is True
        assert "@[小美]：{试试这一杯。}" in unit["text"]
        assert "{旁白补充卖点。}" in unit["text"]
