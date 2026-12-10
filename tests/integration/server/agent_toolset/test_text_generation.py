"""Tests for text_generation."""

import asyncio
import json

from lib.artifacts.artifact_manifest import ArtifactKey, ProjectArtifactManifestAdapter
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION
from server.services.episodes.script_authoring import GenerateScriptPlanRequest, generate_script_plan
from server.services.runtime import ToolRequest
from tests.fakes import use_text_generator
from tests.integration.server.agent_tool_support import (
    ToolHarness,
    problem_of,
    run_declared_tool,
)


async def test_normalize_drama_script_registers_the_frozen_explicit_source_basis(
    fake_ctx: ToolHarness, monkeypatch, video_request_facts
) -> None:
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
