import asyncio
import json
import logging
import threading
from pathlib import Path
from typing import cast

import pytest

from lib.artifacts.artifact_activation import activate_artifact_target_state
from lib.config.resolver import ConfigResolver
from lib.project.project_migrations import CURRENT_SCHEMA_VERSION
from lib.script.formal_script import content_fingerprint
from lib.script.script_document import finish_script_document, prepare_script_entries
from lib.script.script_generator import AdScriptRejected, ScriptGenerator
from lib.script.script_plan_files import script_plan_path
from lib.speech.speech_composition import SpeechAdmissionError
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

    @pytest.mark.parametrize("case", SPEECH_CONTRACT_CASES, ids=lambda case: case.route_id)
    def test_six_route_machine_candidates_preserve_mixed_speech_and_mark_replan(self, case: SpeechContractCase) -> None:
        original = case.unit()
        data = {case.kind: [case.unit()]}

        out = _finish_document(data, episode=1, content_mode=case.content_mode, generation_mode=case.generation_mode)

        assert out[case.kind][0]["needs_replan"] is True
        assert {key: value for key, value in out[case.kind][0].items() if key != "needs_replan"} == original


_VEO = "gemini-vertex/veo-3.1-generate-001"


_KIND_TO_MODES: dict[str, tuple[str, str | None]] = {
    "segments": ("narration", None),
    "scenes": ("drama", None),
    "shots": ("ad", None),
    "video_units": ("narration", "reference_video"),
}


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


class TestAdReferenceSkeletonUnity:
    """ad + reference_video 生成自包含 video_units 且不携带生成模式标记。"""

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
