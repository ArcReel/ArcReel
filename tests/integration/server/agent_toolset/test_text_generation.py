"""Tests for text_generation."""

import asyncio
import json
import threading
from pathlib import Path
from typing import Any, ClassVar

import pytest

from lib.artifacts.artifact_activation import register_current_artifact
from lib.artifacts.artifact_manifest import ArtifactKey, ProjectArtifactManifestAdapter
from lib.backends.providers import CallPurpose
from lib.backends.text_backends.base import TextOutputTruncatedError
from lib.backends.text_backends.reasoning import UnsupportedReasoningEffortError
from lib.config.resolver import ProviderModel
from lib.generation.generation_result import GenerationAction
from lib.generation.video_request_facts import VideoRequestFactsFailure
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION
from lib.script import script_review
from server.agent_toolset.envelope import json_value
from server.agent_toolset.orientation import GET_MODEL_CAPABILITIES
from server.services.episodes.script_authoring import GenerateScriptPlanRequest, generate_script_plan
from server.services.runtime import ToolRequest
from server.services.tasks.generation_context import ImageLaneResult
from server.text_generation import TextGenerationRequest, TextGenerationResult
from tests.factories import make_video_request_facts, seed_endpoint_fixed_video_model
from tests.fakes import FakeTextGenerator, use_text_generator
from tests.integration.server.agent_tool_support import (
    ToolHarness,
    nr_source,
    problem_of,
    run_declared_tool,
    rv_source,
    said,
    use_fake_caps,
)


def _as_json(value: Any) -> Any:
    """Agent 收到的 JSON 形态（如 int 键变为字符串）。"""
    return json.loads(json.dumps(value, ensure_ascii=False))


async def test_get_image_capabilities_reports_each_selected_lane(fake_ctx, monkeypatch):
    async def lane(project_name, project, path, bucket):
        assert project_name == fake_ctx.project_name
        return ImageLaneResult(
            provider_model=ProviderModel(provider_id="local", model_id=f"{bucket}-model"),
            backend_name="local",
            backend_model=f"{bucket}-model",
            resolution=None,
            max_reference_images=0 if bucket == "t2i" else None,
        )

    monkeypatch.setattr("server.services.project.orientation.project_image_lane", lane)
    outcome = await run_declared_tool("get_model_capabilities", fake_ctx, {"media_type": "image"})
    assert outcome.problem is None
    assert outcome.value == {
        "media_type": "image",
        "image": {
            "t2i": {"provider": "local", "model": "t2i-model", "max_reference_images": 0},
            "i2i": {"provider": "local", "model": "i2i-model", "max_reference_images": None},
        },
    }


async def test_get_image_capabilities_reports_model_missing_from_catalog_with_provider_guidance(fake_ctx, monkeypatch):
    """模型已不在供应商清单时沿用任务失败的稳定码与「去配置供应商」指引，不塌成通用的解析失败。"""
    from lib.catalog.errors import ModelNotInCatalogError

    async def lane(project_name, project, path, bucket):
        if bucket == "i2i":
            raise ModelNotInCatalogError(provider_id="gemini-aistudio", model_id="retired-image", media_type="image")
        return ImageLaneResult(
            provider_model=ProviderModel(provider_id="local", model_id="t2i-model"),
            backend_name="local",
            backend_model="t2i-model",
            resolution=None,
            max_reference_images=None,
        )

    monkeypatch.setattr("server.services.project.orientation.project_image_lane", lane)
    outcome = await run_declared_tool("get_model_capabilities", fake_ctx, {"media_type": "image"})
    assert outcome.problem is None
    assert outcome.value["image"]["t2i"] == {"provider": "local", "model": "t2i-model", "max_reference_images": None}
    problem = outcome.value["image"]["i2i"]["problem"]
    assert problem["code"] == "model_not_in_provider_catalog"
    assert problem["action"] == GenerationAction.CONFIGURE_PROVIDER
    assert problem["params"] == {"provider": "gemini-aistudio", "model": "retired-image"}


async def test_get_video_capabilities_happy(fake_ctx: ToolHarness, set_video_request_facts) -> None:
    set_video_request_facts(make_video_request_facts(provider_id="fake", model_id="fake-video"))
    use_fake_caps(fake_ctx, provider_id="fake", supported_durations=[4, 6, 8])
    out = await run_declared_tool(GET_MODEL_CAPABILITIES, fake_ctx, {"media_type": "video"})
    assert out.problem is None
    assert out.value is not None
    assert out.value["video"]["provider_id"] == "fake"


async def test_get_video_capabilities_resolves_by_project(fake_ctx: ToolHarness, video_request_facts) -> None:
    """能力按项目生成模式解析：工具不收集号，集号入参作为多余参数被拒、不触发解析。"""
    resolver = use_fake_caps(fake_ctx, provider_id="fake", supported_durations=[4, 6, 8])
    assert (await run_declared_tool(GET_MODEL_CAPABILITIES, fake_ctx, {"media_type": "video"})).problem is None
    rejected = await run_declared_tool(GET_MODEL_CAPABILITIES, fake_ctx, {"episode_id": 3})
    assert rejected.problem is not None
    assert rejected.problem.code == "invalid_request"
    assert resolver.generation_type_calls == ["i2v"]


async def test_get_video_capabilities_annotates_reference_unit_tiers(
    fake_ctx: ToolHarness, set_video_request_facts
) -> None:
    """带图档位取 r2v 桶事实的收窄结果；Agent 只收到一处无图档位及其失败原因。"""
    set_video_request_facts(
        {
            "r2v": make_video_request_facts(
                route="reference_video", generation_type="r2v", supported_durations=(4, 6, 8), allowed_durations=(8,)
            ),
            "i2v": VideoRequestFactsFailure("reference_capability_unavailable", (("capability", "i2v"),)),
        }
    )
    fake_ctx.pm.project_payload["generation_mode"] = "reference_video"
    use_fake_caps(
        fake_ctx,
        provider_id="gemini-aistudio",
        model="veo-3.1-generate-preview",
        supported_durations=[4, 6, 8],
        generation_mode="reference_video",
    )
    out = await run_declared_tool(GET_MODEL_CAPABILITIES, fake_ctx, {"media_type": "video"})
    assert out.problem is None, out
    payload = _as_json(out.value)["video"]
    assert payload["reference_unit_durations"] == {
        "with_references": [8],
        "with_references_endpoint_fixed": False,
        "with_references_endpoint_fixed_reason": None,
        "without_references": None,
        "without_references_endpoint_fixed": False,
        "without_references_endpoint_fixed_reason": None,
        "excluded": None,
        "problem": {
            "code": "reference_capability_unavailable",
            "params": {"capability": "i2v"},
            "action": "configure_video_model",
        },
        "units": {},
    }
    assert payload["supported_durations"] == [4, 6, 8]


async def test_get_video_capabilities_reports_both_successful_buckets(
    fake_ctx: ToolHarness, set_video_request_facts
) -> None:
    """两桶各自成功时 ``reference_unit_durations`` 各带一套档位。"""
    set_video_request_facts(
        {
            "r2v": make_video_request_facts(
                route="reference_video", generation_type="r2v", supported_durations=(4, 6, 8), allowed_durations=(8,)
            ),
            "i2v": make_video_request_facts(
                route="reference_video", generation_type="i2v", supported_durations=(5, 10), allowed_durations=(5, 10)
            ),
        }
    )
    fake_ctx.pm.project_payload["generation_mode"] = "reference_video"
    use_fake_caps(
        fake_ctx,
        provider_id="gemini-aistudio",
        model="veo-3.1-generate-preview",
        supported_durations=[4, 6, 8],
        generation_mode="reference_video",
    )

    out = await run_declared_tool(GET_MODEL_CAPABILITIES, fake_ctx, {"media_type": "video"})
    payload = _as_json(out.value)["video"]

    assert payload["reference_unit_durations"] == {
        "with_references": [8],
        "with_references_endpoint_fixed": False,
        "with_references_endpoint_fixed_reason": None,
        "without_references": [5, 10],
        "without_references_endpoint_fixed": False,
        "without_references_endpoint_fixed_reason": None,
        "excluded": {},
        "problem": None,
        "units": {},
    }


@pytest.mark.parametrize("fixed_bucket", ["i2v", "r2v"])
async def test_get_video_capabilities_reports_endpoint_fixed_per_bucket(
    fake_ctx: ToolHarness, db_factory, fixed_bucket: str
) -> None:
    from lib.config.resolver import ConfigResolver

    fixed_model = await seed_endpoint_fixed_video_model(db_factory, reference_images=True)
    veo = "gemini-vertex/veo-3.1-generate-001"
    fake_ctx.pm.project_payload.update(
        {
            "generation_mode": "reference_video",
            "video_provider_r2v": fixed_model if fixed_bucket == "r2v" else veo,
            "video_provider_i2v": fixed_model if fixed_bucket == "i2v" else veo,
        }
    )
    fake_ctx.config_resolver = ConfigResolver(db_factory)
    out = await run_declared_tool(GET_MODEL_CAPABILITIES, fake_ctx, {"media_type": "video"})
    assert out.problem is None, out
    payload = _as_json(out.value)["video"]
    tiers = payload["reference_unit_durations"]
    assert tiers["with_references_endpoint_fixed"] is (fixed_bucket == "r2v")
    assert tiers["without_references_endpoint_fixed"] is (fixed_bucket == "i2v")
    assert tiers["with_references_endpoint_fixed_reason"] == ("endpoint" if fixed_bucket == "r2v" else None)
    assert tiers["without_references_endpoint_fixed_reason"] == ("endpoint" if fixed_bucket == "i2v" else None)
    assert tiers["with_references"] == ([] if fixed_bucket == "r2v" else [8])
    assert tiers["without_references"] == ([] if fixed_bucket == "i2v" else [4, 6, 8])


@pytest.mark.parametrize(
    ("generation_mode", "content_mode"),
    [("storyboard", "drama"), ("reference_video", "ad")],
)
async def test_get_video_capabilities_skips_tiers_off_episode_reference_path(
    fake_ctx: ToolHarness, video_request_facts, generation_mode: str, content_mode: str
) -> None:
    """非剧集参考路径不补该字段：其它路径没有逐 unit 引用状态，ad 分镜时长也不受档位枚举管辖。"""
    use_fake_caps(
        fake_ctx,
        provider_id="gemini-aistudio",
        model="veo-3.1-generate-preview",
        supported_durations=[4, 6, 8],
        generation_mode=generation_mode,
        content_mode=content_mode,
    )
    out = await run_declared_tool(GET_MODEL_CAPABILITIES, fake_ctx, {"media_type": "video"})
    payload = _as_json(out.value)["video"]
    assert "reference_unit_durations" not in payload


async def test_get_video_capabilities_shares_rest_resolution_entry(
    fake_ctx: ToolHarness, set_video_request_facts
) -> None:
    """Agent 工具把闭包项目交给单次解析入口，不按项目名回到全局项目目录。"""
    set_video_request_facts(
        make_video_request_facts(
            provider_id="kling", model_id="kling-v3-omni", supported_durations=(5,), allowed_durations=(5,)
        )
    )
    resolver = use_fake_caps(fake_ctx, provider_id="kling", model="kling-v3-omni", supported_durations=[5])
    out = await run_declared_tool(GET_MODEL_CAPABILITIES, fake_ctx, {"media_type": "video"})
    assert out.problem is None, out
    assert _as_json(out.value)["video"]["model"] == "kling-v3-omni"
    assert resolver.project_payloads == [fake_ctx.pm.project_payload]


async def test_get_video_capabilities_duration_constraints_come_from_request_facts(
    fake_ctx: ToolHarness, set_video_request_facts
) -> None:
    """Agent 载荷的 ``duration_constraints`` 取项目主桶的视频请求事实。"""
    set_video_request_facts(
        make_video_request_facts(
            resolution="1080p", allowed_durations=(8,), excluded_durations=((4, "resolution"), (6, "resolution"))
        )
    )
    use_fake_caps(
        fake_ctx, provider_id="gemini-aistudio", model="veo-3.1-generate-preview", supported_durations=[4, 6, 8]
    )
    out = await run_declared_tool(GET_MODEL_CAPABILITIES, fake_ctx, {"media_type": "video"})
    assert out.problem is None, out
    payload = _as_json(out.value)["video"]
    assert payload["duration_constraints"] == {
        "resolution": "1080p",
        "uses_reference_images": False,
        "allowed": [8],
        "excluded": {"4": "resolution", "6": "resolution"},
    }


async def test_get_video_capabilities_reports_request_facts_failure(
    fake_ctx: ToolHarness, set_video_request_facts
) -> None:
    set_video_request_facts(
        VideoRequestFactsFailure(
            "video_supported_durations_incompatible",
            (("provider", "gemini-aistudio"), ("model", "veo-3.1-generate-preview"), ("resolution", "4k")),
        )
    )
    use_fake_caps(
        fake_ctx, provider_id="gemini-aistudio", model="veo-3.1-generate-preview", supported_durations=[4, 6, 8]
    )
    out = await run_declared_tool(GET_MODEL_CAPABILITIES, fake_ctx, {"media_type": "video"})
    assert out.problem is not None
    problem = out.problem.model_dump()
    assert problem["code"] == "video_supported_durations_incompatible"
    assert problem["params"] == {"provider": "gemini-aistudio", "model": "veo-3.1-generate-preview", "resolution": "4k"}
    assert problem["action"] == "configure_video_model"
    assert "video_supported_durations_incompatible（provider=gemini-aistudio" in problem["detail"]


async def test_get_video_capabilities_error(fake_ctx: ToolHarness) -> None:
    use_fake_caps(fake_ctx, error=FileNotFoundError("missing project.json"))
    out = await run_declared_tool(GET_MODEL_CAPABILITIES, fake_ctx, {"media_type": "video"})
    assert out.problem is not None


@pytest.mark.parametrize(
    ("content_mode", "code"), [("ad", "operation_not_admitted"), ("unsupported", "generation_refused")]
)
async def test_generate_script_plan_rejects_inapplicable_content_modes(
    fake_ctx: ToolHarness, content_mode: str, code: str
) -> None:
    fake_ctx.pm.project_payload["content_mode"] = content_mode
    resolver = use_fake_caps(fake_ctx)
    caller_thread = threading.get_ident()

    out = await run_declared_tool("generate_script_plan", fake_ctx, {"episode_id": 1, "dry_run": True})

    assert out.problem is not None
    assert problem_of(out).code == code
    assert resolver.generation_type_calls == []
    assert fake_ctx.pm.project_load_threads
    assert all(thread != caller_thread for thread in fake_ctx.pm.project_load_threads)


@pytest.mark.parametrize("name", ["generate_episode_script", "generate_script_plan", "confirm_script_review"])
@pytest.mark.parametrize("bad", [0, True, "1"])
async def test_text_tools_reject_a_non_positive_or_non_integer_episode(fake_ctx: ToolHarness, name: str, bad) -> None:
    out = await run_declared_tool(name, fake_ctx, {"episode_id": bad})
    assert problem_of(out).code == "invalid_request"


@pytest.mark.parametrize("bad", [0, -1, True, 1.5, "1"])
def test_text_generation_request_rejects_non_positive_or_non_integer_episode(bad: Any) -> None:
    with pytest.raises(ValueError, match="positive integer"):
        TextGenerationRequest(episode=bad)


def _write_formal_script(project_path: Path, episode: int = 1, *, pending: bool = True) -> None:
    """正式脚本：默认带一条待编写条目，提示词编写的准入据此成立。"""
    scripts = project_path / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    segments = (
        [{"segment_id": f"E{episode}S01", "novel_text": "原文", "characters_in_segment": [], "pending_authoring": True}]
        if pending
        else []
    )
    (scripts / f"episode_{episode}.json").write_text(
        json.dumps({"episode": episode, "title": "番外", "segments": segments}), encoding="utf-8"
    )


def _prepare_script_admission(project_path: Path) -> None:
    """工具用例经真实项目与产物清单提供准入输入。"""
    project = json.loads((project_path / "project.json").read_text(encoding="utf-8"))
    project.setdefault("generation_mode", "storyboard")
    project.setdefault("episodes", [{"episode": 1, "script_file": "scripts/episode_1.json"}])
    for entry in project["episodes"]:
        entry.setdefault("script_file", f"scripts/episode_{entry['episode']}.json")
    (project_path / "project.json").write_text(json.dumps(project), encoding="utf-8")
    ProjectArtifactManifestAdapter(project_path).replace_entries_atomically({})
    script_path = project_path / "scripts" / "episode_1.json"
    if script_path.exists():
        script = json.loads(script_path.read_text(encoding="utf-8"))
        script.setdefault("title", "番外")
        script_path.write_text(json.dumps(script), encoding="utf-8")
        register_current_artifact(project_path, ArtifactKey.episode_script(1))


async def test_generate_episode_script_dry_run(fake_ctx: ToolHarness, monkeypatch) -> None:
    from server import text_generation as mod

    project_path = fake_ctx.project_path
    _write_formal_script(project_path)
    (project_path / "project.json").write_text(
        json.dumps({"schema_version": CURRENT_PROJECT_SCHEMA_VERSION, "content_mode": "narration"}), encoding="utf-8"
    )

    class _FakeGenerator:
        project_json: ClassVar[dict[str, Any]] = {}

        def __init__(self, _path, **_kwargs):
            pass

        async def build_prompt(self, _episode, *, instructions=None, **_kwargs):
            return "fake prompt"

    monkeypatch.setattr(mod, "ScriptGenerator", _FakeGenerator)
    _prepare_script_admission(fake_ctx.project_path)
    out = await run_declared_tool("generate_episode_script", fake_ctx, {"episode_id": 1, "dry_run": True})
    assert out.problem is None
    assert "fake prompt" in said(out)


async def test_generate_episode_script_without_formal_script_is_refused(fake_ctx: ToolHarness) -> None:
    """非 ad 项目尚无正式脚本时拒绝编写，并指向内容确认。"""
    (fake_ctx.project_path / "project.json").write_text(
        json.dumps({"schema_version": CURRENT_PROJECT_SCHEMA_VERSION, "content_mode": "narration"}), encoding="utf-8"
    )
    _prepare_script_admission(fake_ctx.project_path)
    out = await run_declared_tool("generate_episode_script", fake_ctx, {"episode_id": 1})
    assert out.problem is not None
    assert "尚无正式脚本" in said(out)
    assert "内容确认" in said(out)


async def test_generate_episode_script_writes_to_default_project_scripts(fake_ctx: ToolHarness, monkeypatch) -> None:
    """output 参数已下线；写出路径必须由 ScriptGenerator 内部决定，handler 不应让 Agent 控制。"""
    from server import text_generation as mod

    project_path = fake_ctx.project_path
    _write_formal_script(project_path)
    (project_path / "project.json").write_text(
        json.dumps({"schema_version": CURRENT_PROJECT_SCHEMA_VERSION, "content_mode": "narration"}), encoding="utf-8"
    )

    captured: dict[str, dict[str, Any]] = {"calls": {}}

    class _FakeGenerator:
        project_json: ClassVar[dict[str, Any]] = {}
        content_mode = "narration"

        @classmethod
        async def create(cls, _path, **_kwargs):
            return cls()

        async def generate(self, **kwargs) -> Path:
            captured["calls"] = kwargs
            kwargs["rewritten_entry_ids"].append("E1S01")
            return project_path / "scripts" / "episode_1.json"

    monkeypatch.setattr(mod, "ScriptGenerator", _FakeGenerator)

    _prepare_script_admission(fake_ctx.project_path)
    out = await run_declared_tool("generate_episode_script", fake_ctx, {"episode_id": 1})
    assert out.problem is None
    assert "output_path" not in captured["calls"]
    assert "scripts/episode_1.json" in said(out)
    assert str(project_path) not in said(out)


async def test_generate_episode_script_ad_skips_script_plan(fake_ctx: ToolHarness, monkeypatch) -> None:
    """ad 一键生成不依赖 script_plan 中间文件与正式脚本：两者都缺也不报错。"""
    from server import text_generation as mod

    project_path = fake_ctx.project_path
    (project_path / "project.json").write_text(
        json.dumps(
            {
                "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
                "content_mode": "ad",
                "target_duration": 30,
                "brief": "夏季新品",
            }
        ),
        encoding="utf-8",
    )

    class _FakeGenerator:
        project_json: ClassVar[dict[str, Any]] = {}
        content_mode = "ad"

        @classmethod
        async def create(cls, _path, **_kwargs):
            return cls()

        async def generate(self, **_kwargs) -> Path:
            return project_path / "scripts" / "episode_1.json"

    monkeypatch.setattr(mod, "ScriptGenerator", _FakeGenerator)
    _prepare_script_admission(fake_ctx.project_path)
    out = await run_declared_tool("generate_episode_script", fake_ctx, {"episode_id": 1})
    assert out.problem is None


async def test_generate_episode_script_entry_ids_reach_the_generator(fake_ctx: ToolHarness, monkeypatch) -> None:
    """entry_ids 原样落到 ScriptGenerator.generate，回执列出本次编写的条目。"""
    from server import text_generation as mod

    project_path = fake_ctx.project_path
    (project_path / "project.json").write_text(
        json.dumps(
            {
                "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
                "content_mode": "ad",
                "target_duration": 30,
                "brief": "夏季新品",
            }
        ),
        encoding="utf-8",
    )
    captured: dict[str, Any] = {}

    class _FakeGenerator:
        project_json: ClassVar[dict[str, Any]] = {}
        content_mode = "ad"

        @classmethod
        async def create(cls, _path, **_kwargs):
            return cls()

        async def generate(self, **kwargs) -> Path:
            captured.update(kwargs)
            kwargs["rewritten_entry_ids"].append("E1S02")
            return project_path / "scripts" / "episode_1.json"

    monkeypatch.setattr(mod, "ScriptGenerator", _FakeGenerator)

    _prepare_script_admission(fake_ctx.project_path)
    out = await run_declared_tool("generate_episode_script", fake_ctx, {"episode_id": 1, "entry_ids": ["E1S02"]})
    assert out.problem is None
    assert captured["entry_ids"] == ("E1S02",)
    assert "E1S02" in said(out)


async def test_generate_episode_script_rewrite_over_existing_prompts_returns_the_loss_list(
    fake_ctx: ToolHarness,
) -> None:
    """Agent 显式重写已有提示词：提交前按同一服务拒绝，回执带服务端丢失清单与认可令牌，不提交任务。"""
    project_path = fake_ctx.project_path
    (project_path / "project.json").write_text(
        json.dumps({"schema_version": CURRENT_PROJECT_SCHEMA_VERSION, "content_mode": "narration"}), encoding="utf-8"
    )
    scripts = project_path / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    segment = {
        "segment_id": "E1S01",
        "novel_text": "原文。",
        "characters_in_segment": [],
        "image_prompt": "手写图片",
        "video_prompt": None,
    }
    (scripts / "episode_1.json").write_text(json.dumps({"episode": 1, "segments": [segment]}), encoding="utf-8")

    _prepare_script_admission(fake_ctx.project_path)
    out = await run_declared_tool(
        "generate_episode_script", fake_ctx, {"episode_id": 1, "entry_ids": ["E1S01"], "rewrite": True}
    )

    assert out.problem is not None
    assert out.problem.code == "prompt_overwrite_required"
    overwrite = (out.problem.params or {})["prompt_overwrite"]
    assert overwrite["revision"] == script_review.published_revision(
        script_review.content_fingerprint(scripts / "episode_1.json")
    )
    assert overwrite["entries"] == [{"id": "E1S01", "fields": ["image_prompt"]}]
    assert overwrite["text"] in said(out)


@pytest.mark.parametrize(
    ("content_mode", "redo_hint"),
    [("narration", "重跑脚本规划"), ("ad", "regenerate=true")],
)
async def test_generate_episode_script_without_pending_entries_says_how_to_rewrite(
    fake_ctx: ToolHarness, monkeypatch, content_mode: str, redo_hint: str
) -> None:
    """没有待编写条目时准入不成立：不调用模型，理由码与制作状态同源，并给出重写指定条目与整份重做的出路。"""
    from server import text_generation as mod

    project_path = fake_ctx.project_path
    items_key = "shots" if content_mode == "ad" else "segments"
    (project_path / "scripts").mkdir(parents=True, exist_ok=True)
    (project_path / "scripts" / "episode_1.json").write_text(
        json.dumps({"episode": 1, "content_mode": content_mode, items_key: []}), encoding="utf-8"
    )
    (project_path / "project.json").write_text(
        json.dumps(
            {"schema_version": CURRENT_PROJECT_SCHEMA_VERSION, "content_mode": content_mode, "target_duration": 30}
        ),
        encoding="utf-8",
    )

    class _UnreachableGenerator:
        @classmethod
        async def create(cls, _path, **_kwargs):
            raise AssertionError("准入不成立时不应构造生成器")

    monkeypatch.setattr(mod, "ScriptGenerator", _UnreachableGenerator)
    _prepare_script_admission(fake_ctx.project_path)
    out = await run_declared_tool("generate_episode_script", fake_ctx, {"episode_id": 1})

    problem = problem_of(out)
    assert problem.code == "operation_not_admitted"
    assert problem.params == {"operation": "author_prompts", "reason": "no_pending_authoring"}
    message = said(out)
    assert "没有待编写的条目" in message
    assert "entry_ids" in message
    assert redo_hint in message


async def test_generate_episode_script_reports_unbound_scene_mentions(fake_ctx: ToolHarness, monkeypatch) -> None:
    """写出的剧本里，被重写条目的画面描述若有对不上参考图的 @[名称]，回执带 warnings。"""
    from lib.script.storyboard_mentions import WARN_STORYBOARD_MENTION_UNBOUND
    from server import text_generation as mod

    project_path = fake_ctx.project_path
    (project_path / "project.json").write_text(
        json.dumps(
            {
                "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
                "content_mode": "ad",
                "target_duration": 30,
                "brief": "夏季新品",
                "characters": {"主播": {"description": "出镜"}},
            }
        ),
        encoding="utf-8",
    )
    fake_ctx.pm.project_payload["characters"] = {"主播": {"description": "出镜"}}
    fake_ctx.pm.script_payload = {
        "episode": 1,
        "content_mode": "ad",
        "shots": [
            {"shot_id": "E1S01", "characters_in_shot": ["主播"], "image_prompt": "@[主播]举起@[神秘商品]"},
            {"shot_id": "E1S02", "characters_in_shot": [], "image_prompt": "@[主播]微笑"},
        ],
    }

    class _FakeGenerator:
        project_json: ClassVar[dict[str, Any]] = {}

        @classmethod
        async def create(cls, _path, **_kwargs):
            return cls()

        async def generate(self, **kwargs) -> Path:
            kwargs["rewritten_entry_ids"].append("E1S02")
            return project_path / "scripts" / "episode_1.json"

    monkeypatch.setattr(mod, "ScriptGenerator", _FakeGenerator)

    _prepare_script_admission(fake_ctx.project_path)
    out = await run_declared_tool("generate_episode_script", fake_ctx, {"episode_id": 1, "entry_ids": ["E1S02"]})

    assert out.problem is None
    assert isinstance(out.value, TextGenerationResult)
    payload = json_value(out.value)
    assert payload["warnings"] == [
        {"key": WARN_STORYBOARD_MENTION_UNBOUND, "params": {"unit_id": "E1S02", "name": "主播"}}
    ]
    assert "主播" in payload["message"]


async def test_generate_episode_script_unknown_entry_id_is_refused_not_internal(
    fake_ctx: ToolHarness, monkeypatch
) -> None:
    """点名了正式脚本里没有的条目：报「拒绝生成」，不冒成 internal_error 引导 Agent 原样重试。"""
    from lib.script.script_generator import PromptAuthoringTargetError
    from server import text_generation as mod

    project_path = fake_ctx.project_path
    (project_path / "project.json").write_text(
        json.dumps(
            {
                "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
                "content_mode": "ad",
                "target_duration": 30,
                "brief": "夏季新品",
            }
        ),
        encoding="utf-8",
    )

    class _FakeGenerator:
        project_json: ClassVar[dict[str, Any]] = {}

        @classmethod
        async def create(cls, _path, **_kwargs):
            return cls()

        async def generate(self, **_kwargs) -> Path:
            raise PromptAuthoringTargetError("entry_ids 不在第 1 集正式脚本内: ['E9U99']")

    monkeypatch.setattr(mod, "ScriptGenerator", _FakeGenerator)
    _prepare_script_admission(fake_ctx.project_path)
    out = await run_declared_tool("generate_episode_script", fake_ctx, {"episode_id": 1, "entry_ids": ["E9U99"]})

    assert out.problem is not None
    text = said(out)
    assert "编写范围无效" in text
    assert "generate_episode_script 失败" not in text


def _narration_formal_script(project_path: Path) -> None:
    _write_formal_script(project_path)
    (project_path / "project.json").write_text(
        json.dumps({"schema_version": CURRENT_PROJECT_SCHEMA_VERSION, "content_mode": "narration"}), encoding="utf-8"
    )
    _prepare_script_admission(project_path)


async def test_generate_episode_script_unit_rejected_before_the_model_is_an_input_problem(
    fake_ctx: ToolHarness, monkeypatch, set_video_request_facts
) -> None:
    """正式脚本单元没过编写前的预判：问题码与参数原样透出、归为修改输入，不冒成 internal_error 引导重试。"""
    set_video_request_facts(make_video_request_facts(route="reference_video", generation_type="i2v"))
    fake_ctx.pm.project_payload.update(
        {
            "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
            "content_mode": "narration",
            "generation_mode": "reference_video",
            "characters": {"主角": {"description": "d"}},
            "scenes": {"酒馆": {"description": "d"}},
            "props": {},
            "episodes": [{"episode": 1, "script_file": "scripts/episode_1.json", "generation_mode": "reference_video"}],
        }
    )
    (fake_ctx.project_path / "project.json").write_text(
        json.dumps(fake_ctx.pm.project_payload, ensure_ascii=False), encoding="utf-8"
    )
    long_line = "他站在门口足足看了半晌才缓缓开口说出这句迟到了整整十年的道歉与告别" * 2
    scripts = fake_ctx.project_path / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    (scripts / "episode_1.json").write_text(
        json.dumps(
            {
                "episode": 1,
                "title": "第1集",
                "content_mode": "narration",
                "video_units": [
                    {"unit_id": "E1U01", "text": "@[主角] 推开 @[酒馆] 的门", "duration_seconds": 4},
                    {
                        "unit_id": "E1U04",
                        "text": f"@[主角] 推开 @[酒馆] 的门\n@[主角]：{{{long_line}}}",
                        "duration_seconds": 4,
                        "pending_authoring": True,
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    _prepare_script_admission(fake_ctx.project_path)
    model = FakeTextGenerator(AssertionError("预判拦下的单元不应调用文本模型"))
    use_text_generator(monkeypatch, model.create)

    out = await run_declared_tool("generate_episode_script", fake_ctx, {"episode_id": 1})

    problem = problem_of(out).model_dump()
    assert (problem["code"], problem["action"]) == (
        "prompt_authoring_dialogue_overload",
        GenerationAction.FIX_INPUT.value,
    )
    assert {key: problem["params"][key] for key in ("unit_id", "position", "duration_seconds")} == {
        "unit_id": "E1U04",
        "position": 2,
        "duration_seconds": 4,
    }
    assert float(problem["params"]["spoken_seconds"]) > 4
    assert "generate_episode_script 失败" not in said(out)
    assert model.requests == []


async def test_generate_episode_script_without_anything_to_write_marks_the_result(
    fake_ctx: ToolHarness, monkeypatch
) -> None:
    """只补缺而范围内没有待编写的条目：未调用文本模型，结果带上空操作标记，Web 据此提示勾选覆盖。"""
    _narration_formal_script(fake_ctx.project_path)
    script_path = fake_ctx.project_path / "scripts" / "episode_1.json"
    script = json.loads(script_path.read_text(encoding="utf-8"))
    script["segments"][0].update(pending_authoring=False, image_prompt="手写画面", video_prompt="手写镜头")
    script_path.write_text(json.dumps(script), encoding="utf-8")
    original = script_path.read_bytes()

    model = FakeTextGenerator(AssertionError("没有待编写条目时不应调用文本模型"))
    use_text_generator(monkeypatch, model.create)
    out = await run_declared_tool("generate_episode_script", fake_ctx, {"episode_id": 1, "entry_ids": ["E1S01"]})

    assert out.problem is None
    assert isinstance(out.value, TextGenerationResult)
    assert out.value.no_pending_authoring is True
    assert script_path.read_bytes() == original
    assert model.requests == []
    assert "没有待编写的条目" in out.value.message


async def test_generate_episode_script_facts_failure_reports_the_real_problem(
    fake_ctx: ToolHarness, set_video_request_facts
) -> None:
    """分镜档位的视频请求事实解析不出：报真实问题码、参数与「去配置供应商」，不冒成 internal_error 引导重试。"""
    (fake_ctx.project_path / "project.json").write_text(
        json.dumps(
            {
                "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
                "content_mode": "ad",
                "target_duration": 30,
                "brief": "夏季新品",
            }
        ),
        encoding="utf-8",
    )
    set_video_request_facts(
        VideoRequestFactsFailure(
            "video_supported_durations_incompatible",
            (("provider", "p"), ("model", "m"), ("resolution", "1080p"), ("capability", "i2v")),
        )
    )

    _prepare_script_admission(fake_ctx.project_path)
    out = await run_declared_tool("generate_episode_script", fake_ctx, {"episode_id": 1, "dry_run": True})

    assert out.problem is not None
    problem = problem_of(out).model_dump()
    assert (problem["code"], problem["action"], problem["params"]) == (
        "video_supported_durations_incompatible",
        "configure_provider",
        {"provider": "p", "model": "m", "resolution": "1080p", "capability": "i2v"},
    )
    assert "video_supported_durations_incompatible（provider=p, model=m, resolution=1080p" in said(out)


@pytest.mark.parametrize("scope", ["all", "stale", None])
async def test_generate_episode_script_rejects_removed_scope_with_migration_note(
    fake_ctx: ToolHarness, scope: str | None
) -> None:
    """scope 已取消：传入即拒绝（不论取值），说明改用默认范围或 entry_ids。"""
    out = await run_declared_tool("generate_episode_script", fake_ctx, {"episode_id": 1, "scope": scope})
    assert problem_of(out).code == "invalid_request"
    text = said(out)
    assert "scope 参数已取消" in text
    assert "entry_ids" in text


async def test_generate_episode_script_does_not_wait_for_script_plan_review(fake_ctx: ToolHarness) -> None:
    """编写只读正式脚本：脚本规划重跑后尚未确认也不阻塞编写，真实生成器按正式脚本渲染编写 prompt。"""
    project_path = fake_ctx.project_path
    scripts = project_path / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    pending_segment = {
        "segment_id": "E1S01",
        "duration_seconds": 4,
        "novel_text": "张三推门走进酒馆。",
        "characters_in_segment": [],
        "image_prompt": None,
        "video_prompt": None,
        "pending_authoring": True,
    }
    (scripts / "episode_1.json").write_text(
        json.dumps({"episode": 1, "content_mode": "narration", "segments": [pending_segment]}, ensure_ascii=False),
        encoding="utf-8",
    )
    drafts = project_path / "drafts" / "episode_1"
    drafts.mkdir(parents=True)
    (drafts / "script_plan_segments.json").write_text("rerun script_plan", encoding="utf-8")
    project = {
        "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
        "content_mode": "narration",
        "episodes": [
            {"episode": 1, "script_plan_review": {"fingerprint": "sha256-v1:" + "0" * 64, "confirmed_at": "t"}}
        ],
    }
    (project_path / "project.json").write_text(json.dumps(project), encoding="utf-8")
    assert script_review.review_status(project_path, project, 1) == "pending_review"

    _prepare_script_admission(fake_ctx.project_path)
    out = await run_declared_tool("generate_episode_script", fake_ctx, {"episode_id": 1, "dry_run": True})

    assert out.problem is None, out
    assert "张三推门走进酒馆。" in said(out)


async def test_drama_script_plan_uses_dynamic_duration_schema(
    fake_ctx: ToolHarness, monkeypatch, set_video_request_facts
) -> None:
    """drama 剧本规划复用按 supported_durations 构造的动态 schema：合法 duration 经模型
    校验并补全默认字段落盘；超出枚举的 duration 触发 fail-loud，不静默放行也不写盘。"""
    source_dir = fake_ctx.project_path / "source"
    source_dir.mkdir(parents=True, exist_ok=True)
    (source_dir / "episode_1.txt").write_text("林清立于窗前。", encoding="utf-8")
    fake_ctx.pm.project_payload["content_mode"] = "drama"
    fake_ctx.pm.project_payload["characters"] = {"林清": {"description": "主角"}}
    fake_ctx.pm.mirror_to_disk()
    set_video_request_facts(make_video_request_facts(supported_durations=(4, 6, 8), allowed_durations=(4, 6, 8)))

    base_scene = {
        "scene_id": "E1S01",
        "duration_seconds": 8,
        "characters_in_scene": ["林清"],
        "scene_description": "林清立于窗前。",
    }
    bad_scene = {**base_scene, "duration_seconds": 5}

    from lib.episode.episode_paths import SCRIPT_PLAN_FILENAMES

    use_text_generator(monkeypatch, FakeTextGenerator(json.dumps({"title": "t", "scenes": [bad_scene]})).create)
    rejected = await run_declared_tool("generate_script_plan", fake_ctx, {"episode_id": 1})
    assert rejected.problem is not None
    assert "script_plan 规范化内容结构校验失败" in said(rejected)
    draft_path = fake_ctx.project_path / "drafts" / "episode_1" / SCRIPT_PLAN_FILENAMES["drama"]
    assert not draft_path.exists()

    use_text_generator(monkeypatch, FakeTextGenerator(json.dumps({"title": "t", "scenes": [base_scene]})).create)
    accepted = await run_declared_tool("generate_script_plan", fake_ctx, {"episode_id": 1})
    assert accepted.problem is None, accepted
    saved = json.loads(draft_path.read_text(encoding="utf-8"))
    assert saved["scenes"][0]["duration_seconds"] == 8
    assert saved["scenes"][0]["source_text"] == ""


async def test_fetch_storyboard_durations_raises_typed_code_when_facts_fail(set_video_request_facts) -> None:
    """分镜桶事实解析不出时按问题码抛错，不回退到任何档位集合。"""
    from lib.generation.video_request_facts import VideoRequestFactsError
    from server import text_generation as mod

    set_video_request_facts(VideoRequestFactsFailure("video_capability_unavailable", (("capability", "i2v"),)))

    with pytest.raises(VideoRequestFactsError) as exc:
        await mod.fetch_storyboard_durations({})

    assert exc.value.code == "video_capability_unavailable"
    assert exc.value.params == {"capability": "i2v"}


async def test_fetch_storyboard_durations_drops_out_of_range_default(set_video_request_facts) -> None:
    """收窄后落在集合外的已保存 default_duration 归 None（回到 auto 档），不拖垮整个工具。

    ``build_normalize_prompt`` 对非成员 default 是 fail-loud 的：用户在 720p 下存过 4 秒、
    改到 1080p 后 Veo 收窄为 [8]，不归 None 会让 normalize_drama_script 直接抛 ValueError。
    """
    from server import text_generation as mod

    set_video_request_facts(make_video_request_facts(supported_durations=(4, 6, 8), allowed_durations=(8,)))

    assert await mod.fetch_storyboard_durations({"default_duration": 4}) == (None, [8])
    assert await mod.fetch_storyboard_durations({"default_duration": 8}) == (8, [8])
    assert await mod.fetch_storyboard_durations({"default_duration": "8"}) == (8, [8])
    assert await mod.fetch_storyboard_durations({"default_duration": True}) == (None, [8])


async def test_fetch_storyboard_durations_borrows_planning_tiers_when_endpoint_fixed(set_video_request_facts) -> None:
    """时长由端点固定的桶没有档位可选，剧本规划借共享的规划档位出篇幅。"""
    from lib.generation.video_request_facts import ENDPOINT_FIXED_PLANNING_DURATIONS
    from server import text_generation as mod

    set_video_request_facts(
        make_video_request_facts(supported_durations=(), allowed_durations=(), duration_endpoint_fixed=True)
    )

    default, durations = await mod.fetch_storyboard_durations({"default_duration": 8})
    assert durations == ENDPOINT_FIXED_PLANNING_DURATIONS
    assert default == 8


async def test_fetch_storyboard_durations_reads_the_bucket_of_the_generation_mode(set_video_request_facts) -> None:
    """分镜桶随项目生成模式定：参考生视频项目读 r2v 桶，其余读 i2v 桶。"""
    from server import text_generation as mod

    set_video_request_facts(
        {
            "i2v": make_video_request_facts(
                generation_type="i2v", supported_durations=(4, 6, 8), allowed_durations=(4, 6)
            ),
            "r2v": make_video_request_facts(
                generation_type="r2v", supported_durations=(4, 6, 8), allowed_durations=(8,)
            ),
        }
    )

    assert (await mod.fetch_storyboard_durations({"generation_mode": "storyboard"}))[1] == [4, 6]
    assert (await mod.fetch_storyboard_durations({"generation_mode": "reference_video"}))[1] == [8]


async def test_normalize_drama_script_dry_run(fake_ctx: ToolHarness, video_request_facts) -> None:
    project_path = fake_ctx.project_path
    src = project_path / "source"
    src.mkdir(parents=True)
    (src / "episode_1.txt").write_text("从前有座山", encoding="utf-8")

    out = await run_declared_tool("generate_script_plan", fake_ctx, {"episode_id": 1, "dry_run": True})
    assert out.problem is None
    assert "DRY RUN" in said(out)


async def test_normalize_drama_script_projects_durable_inputs_once(
    fake_ctx: ToolHarness, monkeypatch, video_request_facts
) -> None:
    from lib.artifacts import artifact_provenance

    source_dir = fake_ctx.project_path / "source"
    source_dir.mkdir(parents=True)
    (source_dir / "episode_1.txt").write_text("从前有座山", encoding="utf-8")
    calls = 0
    original = artifact_provenance.project_script_plan_prompt_inputs

    def counted_projection(*args, **kwargs):
        nonlocal calls
        calls += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(artifact_provenance, "project_script_plan_prompt_inputs", counted_projection)

    result = await run_declared_tool("generate_script_plan", fake_ctx, {"episode_id": 1, "dry_run": True})

    assert result.problem is None, result
    assert calls == 1


async def test_normalize_drama_script_wires_target_language(fake_ctx: ToolHarness, video_request_facts) -> None:
    """normalize 把项目 source_language 透传为 build_normalize_prompt 的 target_language——
    非中文项目的 script_plan 输出语言据此切换，而非恒退默认中文。"""

    fake_ctx.pm.project_payload["source_language"] = "English"
    project_path = fake_ctx.project_path
    src = project_path / "source"
    src.mkdir(parents=True)
    (src / "episode_1.txt").write_text("once upon a time", encoding="utf-8")

    out = await run_declared_tool("generate_script_plan", fake_ctx, {"episode_id": 1, "dry_run": True})
    assert out.problem is None
    assert "English" in said(out)


async def test_normalize_drama_script_rejects_empty_scenes(
    fake_ctx: ToolHarness, monkeypatch, video_request_facts
) -> None:
    """normalize 产出空 scenes → 工具报错，不把空 script_plan 当成功产物写盘（与 _load_drama_script_plan_content 同口径）。"""

    project_path = fake_ctx.project_path
    src = project_path / "source"
    src.mkdir(parents=True)
    (src / "episode_1.txt").write_text("从前有座山", encoding="utf-8")

    class _EmptyGenerator:
        async def generate(self, _request, project_name=None):
            class _R:
                text = json.dumps({"title": "第一集", "scenes": []}, ensure_ascii=False)

            return _R()

    async def fake_create(task_type, project_name=None, **kwargs):
        return _EmptyGenerator()

    use_text_generator(monkeypatch, fake_create)

    out = await run_declared_tool("generate_script_plan", fake_ctx, {"episode_id": 1})
    assert out.problem is not None
    assert not (project_path / "drafts" / "episode_1" / "script_plan_normalized_script.json").exists()


async def test_normalize_drama_script_injects_episode_into_prompt(fake_ctx: ToolHarness, video_request_facts) -> None:
    """规划提示词保留集号，条目 ID 由服务端生成。"""

    project_path = fake_ctx.project_path
    src = project_path / "source"
    src.mkdir(parents=True)
    fake_ctx.pm.project_payload["episodes"].append({"episode": 2, "source_origin": "own"})
    (src / "episode_2.txt").write_text("第二集开场", encoding="utf-8")

    out = await run_declared_tool(
        "generate_script_plan", fake_ctx, {"episode_id": 2, "dry_run": True, "source": "source/episode_2.txt"}
    )
    assert out.problem is None, out
    prompt_text = said(out)
    assert "第 2 集" in prompt_text
    assert "**scene_id**" not in prompt_text


async def test_normalize_drama_script_injects_episode_outline(fake_ctx: ToolHarness, video_request_facts) -> None:
    """分集大纲（故事节点 / 钩子）随 script_plan 注入 normalize prompt（见 ADR 0080）。"""

    project_path = fake_ctx.project_path
    src = project_path / "source"
    src.mkdir(parents=True)
    (src / "episode_1.txt").write_text("从前有座山", encoding="utf-8")
    fake_ctx.pm.project_payload["episodes"] = [
        {
            "episode": 1,
            "title": "初入江湖",
            "hook": "少年坠崖生死未卜",
            "outline": {"story_beats": ["少年下山"], "next_episode_teaser": None},
            "source_origin": "own",
        }
    ]

    out = await run_declared_tool("generate_script_plan", fake_ctx, {"episode_id": 1, "dry_run": True})
    assert out.problem is None, out
    prompt_text = said(out)
    assert "少年下山" in prompt_text
    assert "少年坠崖生死未卜" in prompt_text


async def test_normalize_drama_script_passes_project_name_to_backend(
    fake_ctx: ToolHarness, monkeypatch, video_request_facts
) -> None:
    """工具必须把 ctx.project_name 传给 TextGenerator.create/generate，
    否则项目级文本档位覆盖被跳过，且 usage tracking 会丢 project_name。"""
    from server import text_generation as mod

    project_path = fake_ctx.project_path
    src = project_path / "source"
    src.mkdir(parents=True)
    (src / "episode_1.txt").write_text("从前有座山", encoding="utf-8")
    fake_ctx.pm.mirror_to_disk()

    captured: dict[str, Any] = {}

    class _FakeGenerator:
        project_json: ClassVar[dict[str, Any]] = {}

        async def generate(self, _request, project_name=None):
            captured["generate_project_name"] = project_name
            captured["response_schema"] = _request.response_schema

            class _R:
                text = json.dumps(
                    {
                        "title": "第一集",
                        "scenes": [
                            {
                                "duration_seconds": 4,
                                "segment_break": False,
                                "characters_in_scene": [],
                                "scenes": [],
                                "props": [],
                                "scene_description": "山中清晨",
                                "utterances": [],
                                "source_text": "从前有座山",
                            }
                        ],
                    },
                    ensure_ascii=False,
                )

            return _R()

    async def fake_create(task_type, project_name=None, **kwargs):
        captured["task_type"] = task_type
        captured["create_project_name"] = project_name
        captured["purpose"] = kwargs.get("purpose")
        return _FakeGenerator()

    use_text_generator(monkeypatch, fake_create)

    out = await run_declared_tool("generate_script_plan", fake_ctx, {"episode_id": 1})

    assert out.problem is None, out
    assert captured["task_type"] is mod.TextTaskType.SCRIPT
    assert captured["purpose"] is CallPurpose.SCRIPT_GENERATION
    assert captured["create_project_name"] == "demo", (
        f"normalize_drama_script 必须向 TextGenerator.create 传入 project_name，"
        f"实际传入: {captured.get('create_project_name')!r}"
    )
    assert captured["generate_project_name"] == "demo", (
        f"normalize_drama_script 必须向 TextGenerator.generate 传入 project_name，"
        f"实际传入: {captured.get('generate_project_name')!r}"
    )
    assert "drafts/episode_1/script_plan_normalized_script.json" in said(out)
    assert str(project_path) not in said(out)
    schema = captured["response_schema"].model_json_schema()
    array = schema["properties"]["scenes"]
    assert array["minItems"] == 1
    assert "scene_id" not in schema["$defs"][array["items"]["$ref"].split("/")[-1]]["properties"]
    saved = json.loads((project_path / "drafts/episode_1/script_plan_normalized_script.json").read_text())
    assert saved["scenes"][0]["scene_id"] == "E1S02"


async def test_normalize_drama_script_registers_the_frozen_explicit_source_basis(
    fake_ctx: ToolHarness, monkeypatch, video_request_facts
) -> None:
    from lib.artifacts.artifact_manifest import ArtifactKey, ProjectArtifactManifestAdapter
    from lib.artifacts.artifact_provenance import build_script_plan_basis

    project = {
        **fake_ctx.pm.project_payload,
        "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
        "content_mode": "drama",
        "generation_mode": "storyboard",
        "source_kind": "novel",
        "source_language": "中文",
    }
    fake_ctx.pm.project_payload = project
    project_file = fake_ctx.project_path / "project.json"
    project_file.write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")
    source_path = fake_ctx.project_path / "source" / "episode_1.txt"
    source_path.parent.mkdir(parents=True)
    frozen_source = "被显式选中的生成原文"
    source_path.write_text(frozen_source, encoding="utf-8")
    expected = build_script_plan_basis(frozen_source, episode=1, project=project)

    class _Generator:
        async def generate(self, _request, project_name=None):
            await asyncio.to_thread(source_path.write_text, "等待供应商期间改过的原文", encoding="utf-8")
            latest = {**project, "source_language": "English"}
            fake_ctx.pm.project_payload = latest
            await asyncio.to_thread(project_file.write_text, json.dumps(latest, ensure_ascii=False), encoding="utf-8")
            return type(
                "_Result",
                (),
                {
                    "text": json.dumps(
                        {
                            "title": "第一集",
                            "scenes": [
                                {
                                    "scene_id": "E1S01",
                                    "duration_seconds": 4,
                                    "segment_break": False,
                                    "characters_in_scene": [],
                                    "scenes": [],
                                    "props": [],
                                    "scene_description": "山中清晨",
                                    "utterances": [],
                                    "source_text": frozen_source,
                                }
                            ],
                        },
                        ensure_ascii=False,
                    )
                },
            )()

    async def fake_create(_task_type, project_name=None, **_kwargs):
        return _Generator()

    use_text_generator(monkeypatch, fake_create)

    from dataclasses import replace

    from lib.generation.generation_queue_client import batch_enqueue_and_wait

    result = await generate_script_plan(
        ToolRequest(GenerateScriptPlanRequest(episode_id=1, source="source/episode_1.txt")),
        fake_ctx.scope,
        replace(fake_ctx.caller, batch_waiter=batch_enqueue_and_wait),
        fake_ctx.services,
    )

    assert result.problem is None, result
    entry = ProjectArtifactManifestAdapter(fake_ctx.project_path).get_entry(ArtifactKey.episode_script_plan(1))
    assert entry is not None
    assert entry.basis_digest == expected.digest


async def test_normalize_drama_script_preserves_legacy_request_basis_when_manifest_activates(
    fake_ctx: ToolHarness, monkeypatch, video_request_facts
) -> None:
    from lib.artifacts.artifact_manifest import ArtifactKey, ProjectArtifactManifestAdapter
    from lib.artifacts.artifact_provenance import build_script_plan_basis
    from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION

    project = {
        **fake_ctx.pm.project_payload,
        "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
        "title": "项目",
        "content_mode": "drama",
        "generation_mode": "storyboard",
        "source_kind": "novel",
        "source_language": "中文",
        "overview": {},
        "episodes": [
            {"episode": 1, "title": "第一集", "script_file": "scripts/episode_1.json", "source_origin": "own"}
        ],
    }
    fake_ctx.pm.project_payload = project
    project_file = fake_ctx.project_path / "project.json"
    project_file.write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")
    source_dir = fake_ctx.project_path / "source"
    source_dir.mkdir(parents=True)
    selected_source = source_dir / "episode_1.txt"
    selected_source.write_text("实际发送给供应商的原文", encoding="utf-8")

    expected = build_script_plan_basis("实际发送给供应商的原文", episode=1, project=project)

    class _Generator:
        async def generate(self, _request, project_name=None):
            await asyncio.to_thread(selected_source.write_text, "激活器可重建的另一份原文", encoding="utf-8")
            activated = {**project, "schema_version": CURRENT_PROJECT_SCHEMA_VERSION}
            fake_ctx.pm.project_payload = activated
            await asyncio.to_thread(
                project_file.write_text, json.dumps(activated, ensure_ascii=False), encoding="utf-8"
            )
            return type(
                "_Result",
                (),
                {
                    "text": json.dumps(
                        {
                            "title": "第一集",
                            "scenes": [
                                {
                                    "scene_id": "E1S01",
                                    "duration_seconds": 4,
                                    "segment_break": False,
                                    "characters_in_scene": [],
                                    "scenes": [],
                                    "props": [],
                                    "scene_description": "山中清晨",
                                    "utterances": [],
                                    "source_text": "实际发送给供应商的原文",
                                }
                            ],
                        },
                        ensure_ascii=False,
                    )
                },
            )()

    async def fake_create(_task_type, project_name=None, **_kwargs):
        return _Generator()

    use_text_generator(monkeypatch, fake_create)

    from dataclasses import replace

    from lib.generation.generation_queue_client import batch_enqueue_and_wait

    result = await generate_script_plan(
        ToolRequest(GenerateScriptPlanRequest(episode_id=1, source="source/episode_1.txt")),
        fake_ctx.scope,
        replace(fake_ctx.caller, batch_waiter=batch_enqueue_and_wait),
        fake_ctx.services,
    )

    assert result.problem is None, result
    entry = ProjectArtifactManifestAdapter(fake_ctx.project_path).get_entry(ArtifactKey.episode_script_plan(1))
    assert entry is not None
    assert entry.basis_digest == expected.digest


async def test_normalize_drama_script_marks_mixed_machine_candidate_before_review(
    fake_ctx: ToolHarness, monkeypatch, video_request_facts
) -> None:

    project_path = fake_ctx.project_path
    fake_ctx.pm.project_payload["characters"]["阿离"] = {"description": "少女，青衣"}
    source_dir = project_path / "source"
    source_dir.mkdir(parents=True)
    (source_dir / "episode_1.txt").write_text("从前有座山", encoding="utf-8")
    fake_ctx.pm.mirror_to_disk()

    class _FakeGenerator:
        project_json: ClassVar[dict[str, Any]] = {}

        async def generate(self, _request, project_name=None):
            class _Result:
                text = json.dumps(
                    {
                        "title": "第一集",
                        "scenes": [
                            {
                                "scene_id": "E1S01",
                                "duration_seconds": 4,
                                "segment_break": False,
                                "characters_in_scene": ["阿离"],
                                "scenes": [],
                                "props": [],
                                "scene_description": "阿离站在山门前。",
                                "utterances": [
                                    {"kind": "dialogue", "speaker": "阿离", "text": "我回来了。"},
                                    {"kind": "voiceover", "speaker": None, "text": "三年后。"},
                                ],
                                "source_text": "三年后，阿离回到山门。",
                            }
                        ],
                    },
                    ensure_ascii=False,
                )

            return _Result()

    async def fake_create(_task_type, project_name=None, **_kwargs):
        return _FakeGenerator()

    use_text_generator(monkeypatch, fake_create)

    result = await run_declared_tool("generate_script_plan", fake_ctx, {"episode_id": 1})

    assert result.problem is None, result
    saved = json.loads(
        (project_path / "drafts" / "episode_1" / "script_plan_normalized_script.json").read_text(encoding="utf-8")
    )
    assert saved["scenes"][0]["needs_replan"] is True
    assert [utterance["text"] for utterance in saved["scenes"][0]["utterances"]] == ["我回来了。", "三年后。"]


async def test_normalize_drama_script_defaults_to_the_episode_derived_source(
    fake_ctx: ToolHarness, video_request_facts
) -> None:
    """省略 source 时只读本集派生源文：``source/`` 里的原文与别集派生文件都不进 prompt。

    该目录同时存放整本原文与各集派生文件，把它们一并送进 prompt 会让每一集拿到同一份源文。
    """
    source_dir = fake_ctx.project_path / "source"
    source_dir.mkdir(parents=True)
    (source_dir / "episode_1.txt").write_text("本集派生源文", encoding="utf-8")
    (source_dir / "novel.txt").write_text("整本小说原文", encoding="utf-8")
    (source_dir / "episode_2.txt").write_text("第二集派生源文", encoding="utf-8")

    out = await run_declared_tool("generate_script_plan", fake_ctx, {"episode_id": 1, "dry_run": True})

    assert out.problem is None, out
    prompt_text = said(out)
    assert "本集派生源文" in prompt_text
    assert "整本小说原文" not in prompt_text
    assert "第二集派生源文" not in prompt_text


async def test_normalize_drama_script_rejects_an_empty_explicit_source(fake_ctx: ToolHarness) -> None:
    source_dir = fake_ctx.project_path / "source"
    source_dir.mkdir(parents=True)
    (source_dir / "episode_1.txt").write_text("本集派生源文", encoding="utf-8")

    out = await run_declared_tool("generate_script_plan", fake_ctx, {"episode_id": 1, "source": "", "dry_run": True})

    assert out.problem is not None
    assert "本集规范集原文路径" in problem_of(out).detail


async def test_normalize_drama_script_treats_a_default_source_symlink_escape_as_no_episode_source(
    fake_ctx: ToolHarness,
) -> None:
    source_dir = fake_ctx.project_path / "source"
    source_dir.mkdir(parents=True)
    outside = fake_ctx.data_root / "outside.txt"
    outside.write_text("项目外内容", encoding="utf-8")
    (source_dir / "episode_1.txt").symlink_to(outside)

    out = await run_declared_tool("generate_script_plan", fake_ctx, {"episode_id": 1, "dry_run": True})

    problem = problem_of(out)
    assert "无法读取非空原文" in problem.detail
    assert "项目外内容" not in problem.detail
    assert "source/episode_1.txt" in problem.detail


async def test_normalize_drama_script_refuses_when_the_episode_derived_source_is_missing(
    fake_ctx: ToolHarness,
    video_request_facts,
) -> None:
    """派生文件缺失时报错并指名重建路径，不回落到目录里的原文——那同样不是本集的内容。"""
    source_dir = fake_ctx.project_path / "source"
    source_dir.mkdir(parents=True)
    (source_dir / "novel.txt").write_text("整本小说原文", encoding="utf-8")

    out = await run_declared_tool("generate_script_plan", fake_ctx, {"episode_id": 1, "dry_run": True})

    assert out.problem is not None
    detail = problem_of(out).detail
    assert "source/episode_1.txt" in detail
    assert "恢复本集原文" in detail


async def test_normalize_drama_script_injects_instructions(fake_ctx: ToolHarness, video_request_facts) -> None:
    project_path = fake_ctx.project_path
    src = project_path / "source"
    src.mkdir(parents=True)
    (src / "episode_1.txt").write_text("从前有座山", encoding="utf-8")

    out = await run_declared_tool(
        "generate_script_plan", fake_ctx, {"episode_id": 1, "dry_run": True, "instructions": "打斗场面多拆几个短镜头"}
    )
    assert out.problem is None, out
    prompt_text = said(out)
    assert "# 附加指令" in prompt_text
    assert "打斗场面多拆几个短镜头" in prompt_text


async def test_generate_episode_script_forwards_instructions(fake_ctx: ToolHarness, monkeypatch) -> None:
    """handler 把 instructions 原样转交 ScriptGenerator（dry_run 与生成路径同口径）。"""
    from server import text_generation as mod

    project_path = fake_ctx.project_path
    _write_formal_script(project_path)
    (project_path / "project.json").write_text(
        json.dumps({"schema_version": CURRENT_PROJECT_SCHEMA_VERSION, "content_mode": "narration"}), encoding="utf-8"
    )

    captured: dict[str, Any] = {}

    class _FakeGenerator:
        project_json: ClassVar[dict[str, Any]] = {}
        content_mode = "narration"

        def __init__(self, _path, **_kwargs):
            pass

        @classmethod
        async def create(cls, _path, **_kwargs):
            return cls(_path)

        async def build_prompt(self, _episode, *, instructions=None, **_kwargs):
            captured["build_prompt"] = instructions
            return "fake prompt"

        async def generate(self, *, episode, instructions=None, **_kwargs):
            captured["generate"] = instructions
            return project_path / "scripts" / "episode_1.json"

    monkeypatch.setattr(mod, "ScriptGenerator", _FakeGenerator)

    _prepare_script_admission(fake_ctx.project_path)
    out = await run_declared_tool(
        "generate_episode_script", fake_ctx, {"episode_id": 1, "dry_run": True, "instructions": "偏好特写镜头"}
    )
    assert out.problem is None, out
    assert captured["build_prompt"] == "偏好特写镜头"

    out = await run_declared_tool(
        "generate_episode_script", fake_ctx, {"episode_id": 1, "instructions": "偏好特写镜头"}
    )
    assert out.problem is None, out
    assert captured["generate"] == "偏好特写镜头"


async def test_get_video_capabilities_annotates_each_formal_unit(
    fake_ctx: ToolHarness, set_video_request_facts
) -> None:
    """Agent 的逐单元标注取服务端按可用参考图定桶的同一份结果：登记了角色却缺图的单元落 i2v。"""
    set_video_request_facts(
        {
            "i2v": make_video_request_facts(
                route="reference_video", generation_type="i2v", supported_durations=(5, 10), allowed_durations=(5, 10)
            ),
            "r2v": make_video_request_facts(
                route="reference_video", generation_type="r2v", supported_durations=(4, 6, 8), allowed_durations=(8,)
            ),
        }
    )
    fake_ctx.pm.project_payload["generation_mode"] = "reference_video"
    fake_ctx.pm.script_payload = {
        "episode": 1,
        "content_mode": "narration",
        "generation_mode": "reference_video",
        "video_units": [
            {"unit_id": "E1U1", "text": "镜头1：@[张三] 推门", "duration_seconds": 8},
            {"unit_id": "E1U2", "text": "镜头2：空镜", "duration_seconds": 8},
        ],
    }
    use_fake_caps(
        fake_ctx,
        provider_id="gemini-aistudio",
        model="veo-3.1-generate-preview",
        supported_durations=[4, 6, 8],
        generation_mode="reference_video",
    )
    fake_ctx.pm.mirror_to_disk()

    out = await run_declared_tool(GET_MODEL_CAPABILITIES, fake_ctx, {"media_type": "video"})

    assert out.problem is None, out
    units = _as_json(out.value)["video"]["reference_unit_durations"]["units"]
    assert set(units) == {"E1U1", "E1U2"}
    assert (units["E1U1"]["declared_capability"], units["E1U1"]["hydrated_capability"]) == ("r2v", "i2v")
    assert units["E1U1"]["unavailable_references"] == [{"type": "character", "name": "张三"}]
    assert [problem["code"] for problem in units["E1U1"]["problems"]] == [
        "reference_asset_missing",
        "reference_capability_changed",
    ]
    assert units["E1U1"]["allowed_durations"] == [5, 10]
    assert units["E1U2"]["hydrated_capability"] == "i2v"
    assert units["E1U2"]["problems"] == []


_TRUNCATION_PARAMS = {"provider_id": "custom-3", "model": "my-llm", "custom_model": True}


def _truncated() -> TextOutputTruncatedError:
    return TextOutputTruncatedError(
        provider="openai", model="my-llm", output_tokens=8192, provider_id="custom-3", custom_model=True
    )


def _drama_source(fake_ctx: ToolHarness) -> None:
    src = fake_ctx.project_path / "source"
    src.mkdir(parents=True)
    (src / "episode_1.txt").write_text("从前有座山", encoding="utf-8")


@pytest.mark.parametrize("prepare", [nr_source, rv_source, _drama_source], ids=["narration", "reference", "drama"])
async def test_generate_script_plan_truncation_offers_the_way_out(
    fake_ctx: ToolHarness, monkeypatch, video_request_facts, prepare
) -> None:
    """脚本规划的输出被截断：问题码、出路与分集规划相同，带供应商、模型与是否为自定义模型。"""

    prepare(fake_ctx)

    class _TruncatingGenerator:
        async def generate(self, _request, project_name=None):
            raise _truncated()

    async def fake_create(_task_type, project_name=None, **_kwargs):
        return _TruncatingGenerator()

    use_text_generator(monkeypatch, fake_create)

    problem = problem_of(await run_declared_tool("generate_script_plan", fake_ctx, {"episode_id": 1}))

    assert (problem.code, problem.action, problem.params) == (
        "text_output_truncated",
        GenerationAction.CONFIGURE_PROVIDER,
        _TRUNCATION_PARAMS,
    )
    assert "my-llm" in problem.detail


@pytest.mark.parametrize("prepare", [nr_source, rv_source, _drama_source], ids=["narration", "reference", "drama"])
async def test_script_plan_unsupported_reasoning_guides_reconfiguration(
    fake_ctx: ToolHarness, monkeypatch, video_request_facts, prepare
) -> None:
    prepare(fake_ctx)
    exc = UnsupportedReasoningEffortError(effort="high", endpoint="openai-chat", supported=("low",))

    async def reject_model(*args, **kwargs):
        raise exc

    use_text_generator(monkeypatch, reject_model)
    problem = problem_of(await run_declared_tool("generate_script_plan", fake_ctx, {"episode_id": 1}))
    assert (problem.code, problem.action, problem.params) == (
        exc.code,
        GenerationAction.CONFIGURE_DEFAULT_MODEL,
        exc.params,
    )


async def test_generate_episode_script_truncation_offers_the_way_out(fake_ctx: ToolHarness, monkeypatch) -> None:

    project_path = fake_ctx.project_path
    _write_formal_script(project_path)
    (project_path / "project.json").write_text(
        json.dumps({"schema_version": CURRENT_PROJECT_SCHEMA_VERSION, "content_mode": "narration"}), encoding="utf-8"
    )

    use_text_generator(monkeypatch, FakeTextGenerator(_truncated()).create)
    _prepare_script_admission(project_path)

    problem = problem_of(await run_declared_tool("generate_episode_script", fake_ctx, {"episode_id": 1}))

    assert (problem.code, problem.action, problem.params) == (
        "text_output_truncated",
        GenerationAction.CONFIGURE_PROVIDER,
        _TRUNCATION_PARAMS,
    )


async def test_agent_capability_query_returns_both_end_frame_tiers(fake_ctx, db_factory, monkeypatch):
    from arcreel_catalog_core import DurationConstraints
    from lib.catalog.query import catalog_data
    from lib.config.resolver import ConfigResolver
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
    fake_ctx.pm.project_payload["video_provider_i2v"] = "gemini-vertex/veo-3.1-generate-001"
    fake_ctx.config_resolver = ConfigResolver(db_factory)
    outcome = await run_declared_tool(GET_MODEL_CAPABILITIES, fake_ctx, {"media_type": "video"})
    assert outcome.problem is None, outcome.problem
    payload = _as_json(outcome.value)["video"]
    assert payload["end_frame_unit_durations"] == {
        "without_end_frame": [4, 6, 8],
        "with_end_frame": [4, 6],
        "excluded": {"8": "end_frame"},
        "problem": None,
    }
