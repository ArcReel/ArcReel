"""ScriptGenerator reference_video 分支测试。

提示词编写只读正式剧本的 video_units：默认改写带待编写标记的单元正文，``entry_ids`` 划定范围、``rewrite`` 显式重写；
脚本规划只在内容确认转换（``materialize_script_plan``）里被读取。
"""

import json
from pathlib import Path
from typing import Any

import pytest

from lib.artifacts.artifact_activation import activate_artifact_target_state
from lib.episode.episode_paths import (
    REFERENCE_VIDEO_PROMPT_AUTHORING_QUARANTINE_FILENAME,
    episode_drafts_dir,
)
from lib.generation.video_request_facts import VideoRequestFactsError, VideoRequestFactsFailure
from lib.project.project_manager import ProjectManager
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION
from lib.script import formal_script, script_review
from lib.script.reference_video.draft_validation import DraftViolation
from lib.script.reference_video.text_parser import extract_mentions
from lib.script.script_generator import (
    PromptAuthoringUnitRejected,
    ScriptGenerator,
)
from tests.factories import make_video_request_facts
from tests.fakes import FakeTextGenerator

SCRIPT_PLAN_UNIT = {"unit_id": "E1U01", "text": "@[主角] 推开 @[酒馆] 的门", "duration_seconds": 4}
SCRIPT_PLAN_UNITS_JSON = json.dumps({"units": [SCRIPT_PLAN_UNIT]}, ensure_ascii=False)


def _prompt_authoring_response(*texts: str, title: str = "t") -> str:
    return json.dumps(
        {"title": title, "units": [{"unit_id": f"E1U{i:02}", "text": t} for i, t in enumerate(texts, 1)]},
        ensure_ascii=False,
    )


def _fake_prompt_authoring_generator(*texts: str, first_id: str = "E1U01", repeats: int = 1) -> FakeTextGenerator:
    data = json.loads(_prompt_authoring_response(*texts))
    data["units"][0]["unit_id"] = first_id
    payload = json.dumps(data, ensure_ascii=False)
    return FakeTextGenerator(*([payload] * repeats))


def _idle_generator() -> FakeTextGenerator:
    """被调用即可断言出来的文本生成替身：用例据此判断拦截发生在付费调用之前。"""
    return FakeTextGenerator()


PROMPT_AUTHORING_UNIT_TEXT = "镜头1：中景，平视。@[主角] 推开 @[酒馆] 的门，侧身跨过门槛。"


def _activate_project_artifacts(project_dir: Path, episode: int = 1) -> None:
    """补齐该集的溯源输入后，对项目做一次全量产物激活。

    产物清单是读取已生成产物的唯一口径：落盘本身不代表已登记，未登记的 script_plan 进不了转换。
    ``episode`` 只决定补写哪一集的 ``source/episode_{episode}.txt``；登记范围是整个项目。
    """
    source = project_dir / "source" / f"episode_{episode}.txt"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("原文", encoding="utf-8")
    activate_artifact_target_state(project_dir, bump_schema=False)


def _claim_character_sheet(project_dir: Path, name: str) -> None:
    """给已登记角色落一张资产图并经产物激活认领：正文提及它的单元据此才按 r2v 定桶。"""
    sheet = project_dir / "characters" / f"{name}.png"
    sheet.parent.mkdir(parents=True, exist_ok=True)
    sheet.write_bytes(b"png")
    project_file = project_dir / "project.json"
    project = json.loads(project_file.read_text(encoding="utf-8"))
    project["characters"].setdefault(name, {"description": "d"})["character_sheet"] = f"characters/{name}.png"
    project_file.write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")
    _activate_project_artifacts(project_dir)


def _write_script_plan(project_dir: Path, payload: str, episode: int = 1) -> None:
    """写正式 script_plan 并登记进产物清单。"""
    path = project_dir / "drafts" / f"episode_{episode}" / "script_plan_reference_units.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(payload, encoding="utf-8")
    _activate_project_artifacts(project_dir, episode)


def _script_path(project: Path) -> Path:
    return project / "scripts" / "episode_1.json"


def _write_formal_units(project_dir: Path, units: list[dict[str, Any]], *, title: str = "第1集") -> Path:
    """经写盘统一入口落一份正式剧本；单元默认带待编写标记，显式给出 ``pending_authoring`` 的除外。"""
    project = json.loads((project_dir / "project.json").read_text(encoding="utf-8"))
    script = {
        "title": title,
        "episode": 1,
        "content_mode": project["content_mode"],
        "novel": {"title": project["title"], "chapter": "第1集"},
        "video_units": [{"pending_authoring": True, **unit} for unit in units],
    }
    return ProjectManager.for_project_dir(project_dir).save_script(project_dir.name, script, "episode_1.json")


def _formal_units(project_dir: Path) -> dict[str, dict[str, Any]]:
    script = json.loads(_script_path(project_dir).read_text(encoding="utf-8"))
    return {unit["unit_id"]: unit for unit in script["video_units"]}


@pytest.fixture(autouse=True)
def reference_request_facts(set_video_request_facts):
    """本模块的档位一律来自视频请求事实：缺省两桶同一份 (4, 6, 8)，需要两桶不同或失败的用例就地覆盖。"""
    set_video_request_facts(make_video_request_facts(route="reference_video", generation_type="i2v"))


async def _materialize(generator: ScriptGenerator, episode: int = 1):
    """以当前规划与当前正式剧本为认可对象做内容确认转换；规划缺席时由加载器先行报错。"""
    plan_path = generator.project_path / "drafts" / f"episode_{episode}" / "script_plan_reference_units.json"
    script_path = generator.project_path / "scripts" / f"episode_{episode}.json"
    return await generator.materialize_script_plan(
        episode,
        expected_plan_revision=formal_script.content_fingerprint(plan_path) or "",
        expected_script_fingerprint=formal_script.content_fingerprint(script_path),
        project_update=lambda _project: None,
    )


def _write_reference_project(
    tmp_path: Path, *, video_backend: str, content_mode: str = "narration", resolution: str | None = None
) -> Path:
    """造一个带脚本规划的参考生视频最小项目。

    ``video_backend`` / ``resolution`` 只是项目自报身份；规划读到的档位来自各用例提供的视频请求事实。
    """
    project_dir = tmp_path / "projects" / "proj"
    project_dir.mkdir(parents=True)
    (project_dir / "project.json").write_text(
        """{
          "schema_version": __SCHEMA__,
          "title": "t",
          "content_mode": "__MODE__",
          "generation_mode": "reference_video",
          "video_backend": "__BACKEND__",
          "overview": {"synopsis": "s", "genre": "g", "theme": "th", "world_setting": "w"},
          "style": "国漫",
          "style_description": "水墨",
          "characters": {"主角": {"description": "d"}},
          "scenes": {"酒馆": {"description": "d"}},
          "props": {},
          "episodes": [
            {"episode": 1, "title": "t1", "script_file": "scripts/episode_1.json",
             "generation_mode": "reference_video"}
          ]
        }""".replace("__SCHEMA__", str(CURRENT_PROJECT_SCHEMA_VERSION))
        .replace("__BACKEND__", video_backend)
        .replace("__MODE__", content_mode),
        encoding="utf-8",
    )
    if resolution is not None:
        project_file = project_dir / "project.json"
        project = json.loads(project_file.read_text(encoding="utf-8"))
        project["model_settings"] = {video_backend: {"resolution": resolution}}
        project_file.write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")
    _write_script_plan(project_dir, SCRIPT_PLAN_UNITS_JSON)
    return project_dir


@pytest.fixture
def plan_only_reference_project(tmp_path: Path) -> Path:
    """只有脚本规划、尚无正式剧本的项目：内容确认转换的输入。"""
    return _write_reference_project(tmp_path, video_backend="vidu/vidu2.0", resolution="1080p")


@pytest.fixture
def reference_project(plan_only_reference_project: Path) -> Path:
    """正式剧本里有一个待编写单元（``SCRIPT_PLAN_UNIT``）的项目。"""
    _write_formal_units(plan_only_reference_project, [SCRIPT_PLAN_UNIT])
    return plan_only_reference_project


@pytest.fixture
def wide_tier_reference_project(tmp_path: Path) -> Path:
    """两桶档位不同的用例用的项目：r2v 3–16 秒、i2v 1–16 秒由各用例按桶提供事实。

    参考图约束只做收窄，故「带图档位严于不带图」是唯一有意义的方向。正式剧本由各用例自行写入。
    """
    return _write_reference_project(tmp_path, video_backend="vidu/viduq3-turbo")


@pytest.mark.asyncio
async def test_prompt_authoring_rewrites_only_pending_units(reference_project: Path):
    """已编写、无标记的单元逐字节不变；只有待编写单元的正文被改写，其余字段原样保留。"""
    authored = {
        "unit_id": "E1U01",
        "text": "镜头1：远景。@[主角] 站在 @[酒馆] 门口。",
        "duration_seconds": 4,
        "note": "用户备注",
        "pending_authoring": False,
    }
    pending = {
        "unit_id": "E1U02",
        "text": "@[主角] 走进 @[酒馆]",
        "duration_seconds": 4,
        "note": "新增单元",
        "source_text": "他推门走进酒馆。",
    }
    _write_formal_units(reference_project, [authored, pending])
    before = _formal_units(reference_project)

    rewritten: list[str] = []
    new_text = "镜头1：中景。@[主角] 走进 @[酒馆]，环顾四周。"
    fake_generator = _fake_prompt_authoring_generator(new_text, first_id="E1U02")
    await ScriptGenerator(reference_project, generator=fake_generator).generate(
        episode=1, rewritten_entry_ids=rewritten
    )

    assert rewritten == ["E1U02"]
    prompt = fake_generator.requests[0].prompt
    assert "@[主角] 走进 @[酒馆]" in prompt
    after = _formal_units(reference_project)
    assert json.dumps(after["E1U01"], sort_keys=True) == json.dumps(before["E1U01"], sort_keys=True)
    assert after["E1U02"] == {
        "unit_id": "E1U02",
        "text": new_text,
        "duration_seconds": 4,
        "note": "新增单元",
        "source_text": "他推门走进酒馆。",
    }


@pytest.mark.asyncio
async def test_prompt_authoring_rejects_formal_duration_outside_effective_tiers(
    reference_project: Path, set_video_request_facts
):
    """档位全集 [4, 6, 8] 被分辨率约束收窄到 [4]：正式剧本里 8 秒的单元不再是合法值。
    不能静默取档改写落盘，须 fail-loud 并指向时间线。

    拦截须发生在 TextBackend 调用之前：带引用与不带引用两种生效档位都不接受该时长时，本次编写
    必然失败；放到输出解析阶段才拦，用户已经为它付了费。
    """
    set_video_request_facts(
        make_video_request_facts(
            route="reference_video", generation_type="i2v", supported_durations=(4, 6, 8), allowed_durations=(4,)
        )
    )
    _write_formal_units(
        reference_project,
        [
            {**SCRIPT_PLAN_UNIT, "pending_authoring": False},
            {**SCRIPT_PLAN_UNIT, "unit_id": "E1U04", "duration_seconds": 8},
        ],
    )
    generator = _idle_generator()

    gen = ScriptGenerator(reference_project, generator=generator)
    with pytest.raises(PromptAuthoringUnitRejected, match=r"不在当前生效档位.*时间线") as exc_info:
        await gen.generate(episode=1)
    assert generator.requests == []
    assert (exc_info.value.code, exc_info.value.params) == (
        "prompt_authoring_duration_off_tier",
        {"unit_id": "E1U04", "position": 2, "duration_seconds": 8, "tiers": "4"},
    )


@pytest.mark.asyncio
async def test_no_image_five_second_unit_uses_i2v_facts_through_conversion_and_authoring(
    tmp_path: Path, set_video_request_facts
):
    project = _write_reference_project(tmp_path, video_backend="gemini-aistudio/veo-3.1-generate-preview")
    _write_script_plan(
        project,
        json.dumps(
            {
                "units": [
                    {
                        "unit_id": "E1U01",
                        "text": "镜头1：空镜，街道渐亮。",
                        "duration_seconds": 5,
                        "source_text": "原文",
                    }
                ]
            },
            ensure_ascii=False,
        ),
    )
    set_video_request_facts(
        make_video_request_facts(
            route="reference_video",
            generation_type="i2v",
            provider_id="ark",
            model_id="doubao-seedance-2-0-260128",
            supported_durations=tuple(range(4, 16)),
            allowed_durations=tuple(range(4, 16)),
        )
    )

    generator = ScriptGenerator(
        project,
        generator=_fake_prompt_authoring_generator("镜头1：远景，晨光照亮空旷街道。", first_id="E1U1"),
    )

    await _materialize(generator)
    await generator.generate(episode=1)

    assert _formal_units(project)["E1U1"]["duration_seconds"] == 5


@pytest.mark.asyncio
async def test_no_image_conversion_rejects_unavailable_i2v_even_when_r2v_accepts_duration(
    tmp_path: Path, set_video_request_facts
):
    project = _write_reference_project(tmp_path, video_backend="gemini-aistudio/veo-3.1-generate-preview")
    _write_script_plan(
        project,
        json.dumps({"units": [{"unit_id": "E1U01", "text": "镜头1：空镜，街道渐亮。", "duration_seconds": 8}]}),
    )
    set_video_request_facts(
        {
            "r2v": make_video_request_facts(route="reference_video", generation_type="r2v"),
            "i2v": VideoRequestFactsFailure("reference_capability_unavailable", (("capability", "i2v"),)),
        }
    )

    with pytest.raises(VideoRequestFactsError) as exc:
        await _materialize(ScriptGenerator(project))

    assert exc.value.code == "reference_capability_unavailable"
    assert not _script_path(project).exists()


@pytest.mark.asyncio
async def test_script_generator_narrows_duration_tiers_per_unit_not_episode_wide(
    wide_tier_reference_project: Path, set_video_request_facts
):
    """同集内一个 unit 带参考图（收窄到 3–16 秒）、另一个不带（仍是 1–16 秒）：后者本已合法的
    2 秒不应因前者的收窄被连带改成 3——取档须按每个 unit 自己的参考图状态重算生效档位，
    不套用 episode 级 any(...) 收窄出的粗粒度集合。
    """
    set_video_request_facts(
        make_video_request_facts(
            route="reference_video",
            generation_type="i2v",
            supported_durations=tuple(range(1, 17)),
            allowed_durations=tuple(range(1, 17)),
        )
    )
    project = wide_tier_reference_project
    _write_formal_units(
        project,
        [
            {"unit_id": "E1U01", "text": "@[主角] 推门", "duration_seconds": 3},
            {"unit_id": "E1U02", "text": "空镜", "duration_seconds": 2},
        ],
    )

    fake_generator = _fake_prompt_authoring_generator("镜头1：中景。@[主角] 推门", "镜头1：空镜，风吹过门廊")
    gen = ScriptGenerator(project, generator=fake_generator)
    await gen.generate(episode=1)

    units_by_id = _formal_units(project)
    assert units_by_id["E1U01"]["duration_seconds"] == 3
    assert units_by_id["E1U02"]["duration_seconds"] == 2


@pytest.mark.asyncio
async def test_script_generator_takes_duration_tier_from_final_output_references(
    wide_tier_reference_project: Path, set_video_request_facts
):
    """单元现有正文带引用（带图档位最短 3 秒，2 秒不在其中），编写输出去掉了引用（回落到纯文本档位
    1–16 秒，2 秒合法）：取档须按最终落地的 references 状态重算，不能沿用改写前的正文状态。
    """
    set_video_request_facts(
        make_video_request_facts(
            route="reference_video",
            generation_type="i2v",
            supported_durations=tuple(range(1, 17)),
            allowed_durations=tuple(range(1, 17)),
        )
    )
    project = wide_tier_reference_project
    _write_formal_units(project, [{"unit_id": "E1U01", "text": "@[主角] 推门", "duration_seconds": 2}])

    fake_generator = _fake_prompt_authoring_generator("镜头1：空镜，门廊在风里轻响")
    gen = ScriptGenerator(project, generator=fake_generator)
    await gen.generate(episode=1)

    unit = _formal_units(project)["E1U01"]
    assert extract_mentions(unit["text"]) == []
    assert unit["duration_seconds"] == 2


@pytest.mark.parametrize("i2v_limit", [1, 2])
async def test_prompt_authoring_only_retries_a_speaker_limit_when_another_bucket_can_fit(
    reference_project: Path, set_video_request_facts, i2v_limit: int
) -> None:
    set_video_request_facts(
        {
            bucket: make_video_request_facts(
                route="reference_video",
                generation_type=bucket,
                voice_consistency="native",
                max_reference_audio_count=limit,
            )
            for bucket, limit in (("r2v", 1), ("i2v", i2v_limit))
        }
    )
    _claim_character_sheet(reference_project, "主角")
    text = "@[主角] 推门\n@[主角]{来了。}\n@[路人]{好。}"
    _write_formal_units(reference_project, [{**SCRIPT_PLAN_UNIT, "text": text}])
    generator = _fake_prompt_authoring_generator(text, repeats=2)
    gen = ScriptGenerator(reference_project, generator=generator)
    with pytest.raises(ValueError, match="说话人"):
        await gen.generate(episode=1)
    assert len(generator.requests) == i2v_limit
    assert _formal_units(reference_project)["E1U01"]["text"] == text


def _write_minimal_reference_project(tmp_path: Path, **overrides: Any) -> Path:
    project_dir = tmp_path / "projects" / "proj"
    project_dir.mkdir(parents=True)
    project = {
        "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
        "title": "t",
        "content_mode": "narration",
        "generation_mode": "reference_video",
        "overview": {"synopsis": "s", "genre": "g", "theme": "t", "world_setting": "w"},
        "style": "s",
        "style_description": "d",
        "characters": {},
        "scenes": {},
        "props": {},
        "episodes": [{"episode": 1, "script_file": "scripts/episode_1.json"}],
        **overrides,
    }
    (project_dir / "project.json").write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")
    _write_script_plan(project_dir, SCRIPT_PLAN_UNITS_JSON)
    _write_formal_units(project_dir, [SCRIPT_PLAN_UNIT])
    return project_dir


@pytest.mark.asyncio
async def test_generate_without_r2v_facts_fails_with_the_facts_code_before_the_paid_call(
    tmp_path: Path, set_video_request_facts
):
    """带可用参考图的单元落 r2v：该桶事实解析不出时编写在调用模型前以同族问题码失败。

    档位只来自视频请求事实，不回退到 project.json 自报身份查 registry；i2v 桶可解析也不借用。
    """
    set_video_request_facts(
        {
            "r2v": VideoRequestFactsFailure("reference_capability_unavailable", (("capability", "r2v"),)),
            "i2v": make_video_request_facts(route="reference_video", generation_type="i2v"),
        }
    )
    project_dir = _write_minimal_reference_project(tmp_path)
    _claim_character_sheet(project_dir, "主角")
    generator = _idle_generator()

    gen = ScriptGenerator(project_dir, generator=generator)
    with pytest.raises(VideoRequestFactsError) as exc:
        await gen.generate(episode=1)

    assert exc.value.code == "reference_capability_unavailable"
    assert generator.requests == []


async def test_reference_script_plan_migration_carries_confirmation_forward(
    plan_only_reference_project: Path, set_video_request_facts
):
    """迁移回写让 script_plan 内容指纹漂移；若该集已确认（指纹恰是迁移前内容），须把确认指纹
    平移到迁移后的值，否则仅加载一次规划就会让已确认分集重新等待确认。
    """
    set_video_request_facts(
        make_video_request_facts(
            route="reference_video", generation_type="i2v", supported_durations=(4, 8), allowed_durations=(4, 8)
        )
    )
    drafts = plan_only_reference_project / "drafts" / "episode_1"
    legacy = {"units": [{"unit_id": "E1U01", "text": "@[主角] 转身", "duration_seconds": 4, "duration_override": True}]}
    script_plan_path = drafts / "script_plan_reference_units.json"
    script_plan_path.write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")
    _activate_project_artifacts(plan_only_reference_project)
    before = formal_script.content_fingerprint(script_plan_path)
    assert before is not None

    project_path = plan_only_reference_project / "project.json"
    project = json.loads(project_path.read_text(encoding="utf-8"))
    project["episodes"][0]["script_plan_review"] = {"fingerprint": before, "confirmed_at": "2026-01-01T00:00:00Z"}
    project_path.write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")

    gen = ScriptGenerator(plan_only_reference_project)
    with pytest.raises(script_review.ScriptPlanWriteConflict):
        await gen.materialize_script_plan(
            1,
            expected_plan_revision=before,
            expected_script_fingerprint=None,
            project_update=lambda _p: None,
        )

    after_project = json.loads(project_path.read_text(encoding="utf-8"))
    review = after_project["episodes"][0]["script_plan_review"]
    after = formal_script.content_fingerprint(script_plan_path)
    assert review["fingerprint"] == after
    assert review["fingerprint"] != before


async def test_reference_script_plan_migration_does_not_carry_confirmation_when_duration_is_clamped(
    plan_only_reference_project: Path, set_video_request_facts
):
    """迁移带 warnings（求和时长不在模型档位内，被取档改写）不是纯格式收编：已确认分集
    须重新等待确认，不能平移确认——取档后的秒数不是用户确认时看到的值。
    """
    set_video_request_facts(
        make_video_request_facts(
            route="reference_video", generation_type="i2v", supported_durations=(8,), allowed_durations=(8,)
        )
    )
    drafts = plan_only_reference_project / "drafts" / "episode_1"
    legacy = {"units": [{"unit_id": "E1U01", "text": "@[主角] 转身", "duration_seconds": 4, "duration_override": True}]}
    script_plan_path = drafts / "script_plan_reference_units.json"
    script_plan_path.write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")
    _activate_project_artifacts(plan_only_reference_project)
    before = formal_script.content_fingerprint(script_plan_path)
    assert before is not None

    project_path = plan_only_reference_project / "project.json"
    project = json.loads(project_path.read_text(encoding="utf-8"))
    project["episodes"][0]["script_plan_review"] = {"fingerprint": before, "confirmed_at": "2026-01-01T00:00:00Z"}
    project_path.write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")

    gen = ScriptGenerator(plan_only_reference_project)
    with pytest.raises(script_review.ScriptPlanWriteConflict):
        await gen.materialize_script_plan(
            1,
            expected_plan_revision=before,
            expected_script_fingerprint=None,
            project_update=lambda _p: None,
        )

    assert json.loads(script_plan_path.read_text(encoding="utf-8"))["units"][0]["duration_seconds"] == 8

    after_project = json.loads(project_path.read_text(encoding="utf-8"))
    review = after_project["episodes"][0]["script_plan_review"]
    assert review["fingerprint"] == before


async def test_speech_violation_preserves_canonical_unit_and_locations(reference_project: Path):
    _write_formal_units(
        reference_project,
        [
            {
                "unit_id": "E1U01",
                "duration_seconds": 4,
                "text": "门被推开\n@[主角]：{快走。}\n{风吹过旷野。}",
            }
        ],
    )
    generator = _idle_generator()
    gen = ScriptGenerator(reference_project, generator=generator)

    with pytest.raises(PromptAuthoringUnitRejected) as exc_info:
        await gen.generate(episode=1)

    assert generator.requests == []
    problem = exc_info.value.__cause__
    assert isinstance(problem, DraftViolation)
    assert problem.code == "mixed_speech"
    assert "unit E1U01 发声准入未通过" in str(problem)
    assert "unit 正式脚本 的 unit" not in str(problem)
    assert problem.locations == (
        {"path": ["text"], "line": 1},
        {"path": ["text"], "line": 2},
    )
    assert problem.reason == "character_and_narrator_mixed"
    assert problem.action == "replan_unit"


@pytest.mark.asyncio
async def test_prompt_authoring_duration_off_tier_after_merge_preserves_script(
    wide_tier_reference_project: Path, set_video_request_facts
):
    set_video_request_facts(
        {
            "r2v": make_video_request_facts(
                route="reference_video",
                generation_type="r2v",
                supported_durations=tuple(range(1, 17)),
                allowed_durations=tuple(range(3, 17)),
            ),
            "i2v": make_video_request_facts(
                route="reference_video",
                generation_type="i2v",
                supported_durations=tuple(range(1, 17)),
                allowed_durations=tuple(range(1, 17)),
            ),
        }
    )
    project = wide_tier_reference_project
    _claim_character_sheet(project, "主角")
    _write_formal_units(project, [{"unit_id": "E1U01", "text": "他推门", "duration_seconds": 2}])
    formal_before = _script_path(project).read_bytes()
    with_reference_text = "镜头1：中景，平视。@[主角] 推开门，侧身跨过门槛。"
    gen = ScriptGenerator(project, generator=_fake_prompt_authoring_generator(with_reference_text, repeats=2))

    with pytest.raises(ValueError, match="生效档位"):
        await gen.generate(episode=1)
    assert _script_path(project).read_bytes() == formal_before
    assert not (episode_drafts_dir(project, 1) / REFERENCE_VIDEO_PROMPT_AUTHORING_QUARANTINE_FILENAME).exists()


@pytest.mark.parametrize("failure", ["truncated", "network", "provider", "malformed"])
async def test_reference_nonrepairable_response_leaves_script_untouched(reference_project, failure):
    from lib.backends.text_backends.base import TextOutputTruncatedError

    before = _script_path(reference_project).read_bytes()
    if failure == "malformed":
        generator = FakeTextGenerator('{"units":false}')
        expected = ValueError
    else:
        error = {
            "truncated": TextOutputTruncatedError(provider="fake", model="m"),
            "network": ConnectionError("network"),
            "provider": RuntimeError("provider"),
        }[failure]
        generator = FakeTextGenerator(error)
        expected = type(error)
    with pytest.raises(expected):
        await ScriptGenerator(reference_project, generator=generator).generate(1)
    assert len(generator.requests) == 1
    assert _script_path(reference_project).read_bytes() == before
    assert not (
        episode_drafts_dir(reference_project, 1) / REFERENCE_VIDEO_PROMPT_AUTHORING_QUARANTINE_FILENAME
    ).exists()


@pytest.mark.parametrize(
    ("invalid", "reason"),
    [("duplicate_id", "duplicate resource identity"), ("wrong_episode", "unit_id"), ("extra_body", "references")],
)
async def test_reference_authoring_rejects_invalid_unselected_structure(reference_project, invalid, reason):
    path = _script_path(reference_project)
    script = json.loads(path.read_text())
    other = {**SCRIPT_PLAN_UNIT, "unit_id": "E1U02", "pending_authoring": False}
    if invalid == "duplicate_id":
        other["unit_id"] = "E1U01"
    elif invalid == "wrong_episode":
        other["unit_id"] = "E2U02"
    else:
        other["references"] = ["主角"]
    script["video_units"].append(other)
    path.write_text(json.dumps(script))
    before = path.read_bytes()
    generator = _idle_generator()
    with pytest.raises(ValueError, match=reason):
        await ScriptGenerator(reference_project, generator=generator).generate(1, entry_ids=["E1U01"])
    assert path.read_bytes() == before
    assert generator.requests == []
