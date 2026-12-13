"""Web 和 MCP 共用的增量写稿任务。"""

import asyncio
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from lib.backends.http_status_errors import TextWaitTimeout
from lib.backends.providers import CallPurpose
from lib.backends.text_backends.base import TextGenerationRequest, TextOutputTruncatedError, TextTaskType
from lib.backends.text_backends.reasoning import UnsupportedReasoningEffortError
from lib.backends.text_generator import TextGenerator
from lib.catalog.errors import ModelNotInCatalogError
from lib.config.resolver import NoAvailableProviderError
from lib.episode.episode_ids import episode_resource_id
from lib.episode.episode_source_commands import EpisodeSourceError, read_episode_source
from lib.generation.generation_queue import TaskType
from lib.generation.generation_result import GenerationAction
from lib.generation.video_request_facts import VideoRequestFacts
from lib.i18n import _
from lib.infra.async_thread import run_sync_transaction
from lib.script.script_writer import ScriptWriter, WritingStopped
from server.services.episodes.text_task_queue import submit_text_task
from server.services.runtime import (
    CallerContext,
    PositiveEpisode,
    ProjectScope,
    Services,
    ToolOutcome,
    ToolProblem,
    ToolRequest,
    migration_gate,
    model_not_in_catalog_problem,
    no_available_provider_problem,
    truncation_problem,
    unexpected_problem,
    unsupported_reasoning_effort_problem,
)
from server.services.tasks.video_caps import reference_request_facts_lookup, storyboard_request_facts


class WriteScriptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    episode_id: PositiveEpisode


class RedoScriptRequest(WriteScriptRequest):
    base_revision: int = Field(ge=1, strict=True, description="替换前实际读到的脚本修订号")


def _refused(code: str) -> ToolOutcome[Any]:
    return ToolOutcome(problem=ToolProblem(code, _(code), action=GenerationAction.FIX_INPUT))


def _source_problem(exc: EpisodeSourceError) -> ToolOutcome[Any]:
    return _refused("episode_manage_episode_not_found" if exc.code == "episode_not_found" else exc.code)


async def write_script[T: WriteScriptRequest](
    request: ToolRequest[T], scope: ProjectScope, caller: CallerContext, services: Services
) -> ToolOutcome[Any]:
    if problem := await migration_gate(scope, services):
        return ToolOutcome(problem=problem)
    value = request.value
    try:
        source = await asyncio.to_thread(read_episode_source, services.projects, scope.project_name, value.episode_id)
    except EpisodeSourceError as exc:
        return _source_problem(exc)
    if not source.text.strip():
        return _refused("episode_source_empty")
    return await submit_text_task(
        task_type=TaskType.TEXT_SCRIPT_WRITING,
        operation="redo_script" if isinstance(value, RedoScriptRequest) else "write_script",
        unit_id=episode_resource_id(value.episode_id),
        payload={**value.model_dump(), "source_revision": source.revision},
        scope=scope,
        caller=caller,
        services=services,
    )


async def execute_writing(task: dict[str, Any], scope: ProjectScope, services: Services) -> ToolOutcome[Any]:
    if problem := await migration_gate(scope, services):
        return ToolOutcome(problem=problem)
    payload = task["payload"]
    try:
        source = await asyncio.to_thread(
            read_episode_source, services.projects, scope.project_name, payload["episode_id"]
        )
        if source.revision != payload["source_revision"]:
            return _refused("writing_source_changed")
        writer = await asyncio.to_thread(
            ScriptWriter, services.projects, scope.project_name, source, task["task_id"], payload.get("base_revision")
        )
        if not writer.gaps:
            await run_sync_transaction(writer.finish_covered)
        else:
            if writer.kind == "video_units":
                lookup = reference_request_facts_lookup(writer.project, services.capabilities)
                references = await lookup("r2v")
                if isinstance(references, VideoRequestFacts):
                    writer.reference_durations = references.allowed_durations
                facts = await lookup("i2v")
            else:
                facts = await storyboard_request_facts(writer.project, services.capabilities)
            if isinstance(facts, VideoRequestFacts):
                writer.durations = facts.allowed_durations
            generator = await TextGenerator.create(
                TextTaskType.SCRIPT, scope.project_name, purpose=CallPurpose.SCRIPT_GENERATION, user_id=task["user_id"]
            )
            # 查能力和初始化模型期间也能改原文，发起请求前再复核一次。
            current = await asyncio.to_thread(
                read_episode_source, services.projects, scope.project_name, source.episode_id
            )
            if current.revision != source.revision:
                return _refused("writing_source_changed")
            try:
                await generator.generate(
                    TextGenerationRequest(prompt=writer.prompt(), on_body=writer.feed),
                    project_name=scope.project_name,
                    require_complete=True,
                )
            except TextWaitTimeout:
                # 终止事件迟到不影响已提交的整稿。只有解析完成而未落盘时仍须报告超时。
                if not writer.committed_all or writer.buffer.strip():
                    raise
            if writer.buffer.strip() or writer.gaps:
                return _refused("writing_invalid")
        return ToolOutcome(value={"written_ids": list(dict.fromkeys(writer.ids)), "generation_id": writer.generation})
    except EpisodeSourceError as exc:
        return _source_problem(exc)
    except WritingStopped as exc:
        return _refused(str(exc))
    except TextWaitTimeout as exc:
        problem = ToolProblem(exc.code, _(exc.code))
    except NoAvailableProviderError as exc:
        problem = no_available_provider_problem(exc)
    except UnsupportedReasoningEffortError as exc:
        problem = unsupported_reasoning_effort_problem(exc)
    except ModelNotInCatalogError as exc:
        problem = model_not_in_catalog_problem(exc)
    except TextOutputTruncatedError as exc:
        problem = truncation_problem(exc)
    except Exception as exc:
        unexpected_problem("write_script", exc)
        problem = ToolProblem("writing_interrupted", _("writing_interrupted"))
    return ToolOutcome(problem=problem)
