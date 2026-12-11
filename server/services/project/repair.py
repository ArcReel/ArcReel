"""项目修复通道服务：项目配置/概述/资产 upsert 补丁与项目迁移重试。"""

import asyncio
import logging
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from lib.catalog.errors import ModelNotInCatalogError
from lib.i18n import _ as i18n_message
from lib.infra.api_errors import ApiError
from lib.infra.async_thread import EventLoopBridge, run_sync_transaction
from lib.material.formal_objects import reconcile_and_collect
from lib.project.asset_types import ASSET_SPECS
from lib.project.project_migration_failure import load_migration_failure
from lib.project.project_migrations import migrate_project_with_verdict
from lib.speech.narration_config import NarrationConfigError
from lib.workflow.workflow_plan import WorkflowPlan, WorkflowPlanRequest
from server.services.project.entry import NARRATION_CONFIG_PROBLEMS
from server.services.project.project_settings_patch import (
    AGENT_PROJECT_SETTINGS as PROJECT_SETTINGS,
)
from server.services.project.project_settings_patch import (
    apply_project_settings_patch_sync,
    coerce_project_setting_value,
)
from server.services.runtime import (
    CallerContext,
    NoArguments,
    ProjectScope,
    Services,
    ToolMessage,
    ToolOutcome,
    ToolProblem,
    ToolRequest,
    migration_tool_problem,
    model_not_in_catalog_problem,
    unexpected_problem,
)

logger = logging.getLogger(__name__)

ASSET_TABLES = tuple(spec.bucket_key for spec in ASSET_SPECS.values())
PROJECT_OVERVIEW_FIELDS = ("synopsis", "genre", "theme", "world_setting")


def _zh(key: str, **kwargs: Any) -> str:
    return i18n_message(key, "zh", **kwargs)


class PatchProjectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    table: str | None = Field(
        default=None,
        description=f"（资产 upsert 分支，与 entries 同时给出）资产表，取值 {list(ASSET_TABLES)} 之一",
        json_schema_extra={"enum": [*ASSET_TABLES, None]},
    )
    entries: dict[str, Any] | None = Field(
        default=None,
        description=(
            "（资产 upsert 分支）{ 名称: { description, voice_style 等字段 } } 映射，至少一条；名称不存在则新增、"
            "存在则合并改字段。角色条目可带 derivatives: { 衍生名: { description } }，登记本体之外的另一套外观，"
            "按衍生名合并（同名改描述、新名加入、未提及的保留），description 写相对本体的变化"
        ),
    )
    settings: dict[str, Any] | None = Field(
        default=None,
        description=(
            f"（settings 写入分支）顶层字段映射，可写字段 {list(PROJECT_SETTINGS)}。"
            "narration_delivery 可独立切换。audio_backend 创建或切换项目配音覆盖，"
            "可同时传 narration_voice 与 narration_speed。单独传 audio_backend: null 恢复跟随全局。"
        ),
    )
    overview: dict[str, Any] | None = Field(
        default=None,
        description=(
            f"（项目概述分支）概述字段映射，键须在白名单 {list(PROJECT_OVERVIEW_FIELDS)} 内；只更新传入字段，"
            "概述不存在时创建"
        ),
    )

    @model_validator(mode="after")
    def _validate_shape(self) -> PatchProjectRequest:
        has_upsert = self.table is not None or self.entries is not None
        branches = (has_upsert, self.settings is not None, self.overview is not None)
        if sum(branches) > 1:
            raise ValueError("table/entries、settings、overview 三选一,不能同时给出多个")
        if not any(branches):
            raise ValueError("必须提供 table+entries(资产 upsert)、settings(顶层字段)或 overview(项目概述)之一")
        if has_upsert:
            if self.table is None or self.entries is None:
                raise ValueError("资产 upsert 分支必须同时提供 table 和 entries")
            if self.table not in ASSET_TABLES:
                raise ValueError(f"table 必须是 {list(ASSET_TABLES)} 之一")
            if not self.entries:
                raise ValueError("entries 必须是非空 { 名称: 字段对象 } 映射")
        if self.settings is not None and not self.settings:
            raise ValueError("settings 必须是非空 { 字段名: 值 } 映射")
        if self.overview is not None and not self.overview:
            raise ValueError("overview 必须是非空 { 字段名: 值 } 映射")
        return self


class PatchProjectResult(ToolMessage):
    operation: Literal["assets", "settings", "overview"]
    changes: dict[str, Any]


class RetryProjectMigrationResult(ToolMessage):
    workflow_plan: WorkflowPlan


def _format_settings(changes: dict[str, tuple[str, Any]]) -> str:
    set_items = [(key, value) for key, (operation, value) in changes.items() if operation == "set"]
    cleared = [key for key, (operation, _) in changes.items() if operation == "clear"]
    unchanged = [key for key, (operation, _) in changes.items() if operation == "noop"]
    parts = []
    if set_items:
        parts.append("已更新 " + ", ".join(f"{key}={value}" for key, value in set_items))
    if cleared:
        parts.append("已清除 " + ", ".join(cleared))
    if unchanged:
        parts.append("无变更 " + ", ".join(unchanged))
    icon = "ℹ️" if not set_items and not cleared else "✅"
    return f"{icon} settings: {'; '.join(parts) if parts else '无变更'}"


def _format_overview(changes: dict[str, str]) -> str:
    updated = [key for key, operation in changes.items() if operation == "set"]
    unchanged = [key for key, operation in changes.items() if operation == "noop"]
    parts = []
    if updated:
        parts.append("已更新 " + ", ".join(updated))
    if unchanged:
        parts.append("无变更 " + ", ".join(unchanged))
    return f"{'ℹ️' if not updated else '✅'} overview: {'; '.join(parts) if parts else '无变更'}"


def _format_upsert(table: str, result: dict[str, Any]) -> str:
    added = sorted(result.get("added") or [])
    merged = sorted(result.get("merged") or [])
    noop = sorted(result.get("noop") or [])
    dropped_fields = result.get("dropped_fields") or {}
    dropped_legacy = result.get("dropped_legacy") or {}
    parts = []
    if added:
        parts.append(f"新增 {len(added)} 个: {', '.join(added)}")
    if merged:
        parts.append(f"合并改字段 {len(merged)} 个: {', '.join(merged)}")
    if noop:
        parts.append(f"无可写字段已跳过 {len(noop)} 个: {', '.join(noop)}")
    lines = [
        f"{'ℹ️' if not added and not merged else '✅'} {table}: {'; '.join(parts) if parts else '无变更（所有条目均无可写字段）'}"
    ]
    if dropped_fields:
        detail = "; ".join(f"{name}: {', '.join(fields)}" for name, fields in sorted(dropped_fields.items()))
        lines += [
            f"⚠️  以下字段不在 Agent 可编辑范围,已忽略 → {detail}",
            "   说明: reference_image 由用户上传/系统管理;",
            "   character_sheet / scene_sheet / prop_sheet 由资产生成流水线回写,不可手动设置。",
        ]
    if dropped_legacy:
        detail = "; ".join(f"{name}: {', '.join(fields)}" for name, fields in sorted(dropped_legacy.items()))
        lines.append(f"ℹ️  以下历史字段已废弃,本次未持久化 → {detail}")
    return "\n".join(lines)


def _patch_project_sync(
    request: ToolRequest[PatchProjectRequest],
    scope: ProjectScope,
    services: Services,
    bridge: EventLoopBridge,
) -> tuple[ToolOutcome[PatchProjectResult], bool, Path | None]:
    value = request.value
    try:
        if value.overview is not None:
            overview_patch = value.overview
            for key, field_value in overview_patch.items():
                if key not in PROJECT_OVERVIEW_FIELDS:
                    raise ValueError(f"overview 字段 {key!r} 不在白名单 {list(PROJECT_OVERVIEW_FIELDS)} 内")
                if not isinstance(field_value, str):
                    raise ValueError(f"overview 字段 {key!r} 的值必须是字符串,收到 {field_value!r}")
            changes: dict[str, str] = {}

            def mutate_overview(project_data: dict[str, Any]) -> None:
                overview = project_data.get("overview")
                if not isinstance(overview, dict):
                    overview = {}
                    project_data["overview"] = overview
                for key, field_value in overview_patch.items():
                    changes[key] = "noop" if overview.get(key) == field_value else "set"
                    overview[key] = field_value

            services.projects.update_project(scope.project_name, mutate_overview)
            return (
                ToolOutcome(
                    value=PatchProjectResult(message=_format_overview(changes), operation="overview", changes=changes)
                ),
                False,
                None,
            )
        if value.settings is not None:
            coerced = {}
            try:
                for key, field_value in value.settings.items():
                    if key not in PROJECT_SETTINGS:
                        raise ValueError(f"settings 字段 {key!r} 不在白名单 {list(PROJECT_SETTINGS)} 内")
                    coerced[key] = coerce_project_setting_value(key, field_value)
            except ValueError as exc:
                return ToolOutcome(problem=ToolProblem("invalid_request", str(exc))), False, None
            patch_result = apply_project_settings_patch_sync(
                manager=services.projects,
                project_name=scope.project_name,
                patch=coerced,
                bridge=bridge,
                capabilities=services.capabilities,
            )
            return (
                ToolOutcome(
                    value=PatchProjectResult(
                        message=_format_settings(patch_result.diagnostics),
                        operation="settings",
                        changes=patch_result.diagnostics,
                    )
                ),
                patch_result.removed_remote_style,
                patch_result.project_dir,
            )
        assert value.table is not None
        assert value.entries is not None
        changes = services.projects.upsert_assets(scope.project_name, value.table, value.entries)
        return (
            ToolOutcome(
                value=PatchProjectResult(
                    message=_format_upsert(value.table, changes), operation="assets", changes=changes
                )
            ),
            False,
            None,
        )
    except NarrationConfigError as exc:
        return (
            ToolOutcome(
                problem=ToolProblem("invalid_request", NARRATION_CONFIG_PROBLEMS.get(exc.code, i18n_message(exc.code)))
            ),
            False,
            None,
        )
    except ModelNotInCatalogError as exc:
        return ToolOutcome(problem=model_not_in_catalog_problem(exc)), False, None
    except ApiError as exc:
        return ToolOutcome(problem=ToolProblem("invalid_request", _zh(exc.key, **exc.params))), False, None
    except ValueError as exc:
        return ToolOutcome(problem=ToolProblem("invalid_request", str(exc))), False, None
    except Exception as exc:
        return ToolOutcome(problem=unexpected_problem("patch_project", exc)), False, None


async def patch_project(
    request: ToolRequest[PatchProjectRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[PatchProjectResult]:
    outcome, removed_remote_style, project_dir = await run_sync_transaction(
        _patch_project_sync, request, scope, services, EventLoopBridge.capture()
    )
    if removed_remote_style and project_dir is not None:
        try:
            await reconcile_and_collect(scope.project_name, project_dir)
        except Exception:
            logger.warning("清除风格参考图后回收正式对象失败 project=%s", scope.project_name, exc_info=True)
    return outcome


async def run_project_migration_retry(project_dir: Path) -> ToolProblem | None:
    """Run the project migration chain only; separate from Agent workflow-plan readback."""
    try:
        failure = await run_sync_transaction(migrate_project_with_verdict, project_dir)
    except Exception as exc:
        try:
            residual = await asyncio.to_thread(load_migration_failure, project_dir)
        except FileNotFoundError, ValueError, OSError:
            residual = None
        return migration_tool_problem(residual) if residual else unexpected_problem("retry_project_migration", exc)
    return migration_tool_problem(failure) if failure is not None else None


async def retry_project_migration(
    _request: ToolRequest[NoArguments],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[RetryProjectMigrationResult]:
    project_dir = await asyncio.to_thread(services.projects.get_project_path, scope.project_name)
    if problem := await run_project_migration_retry(project_dir):
        return ToolOutcome(problem=problem)
    try:
        plan = await services.workflow_planner.get_plan(
            scope.project_name,
            WorkflowPlanRequest(),
            user_id=_caller.user_id,
            queue=services.queue,
            config_resolver=services.capabilities,
        )
    except Exception as exc:
        return ToolOutcome(problem=unexpected_problem("retry_project_migration", exc))
    return ToolOutcome(
        value=RetryProjectMigrationResult(
            message="✅ 数据升级已完成，项目解除阻断。当前制作计划：\n" + plan.model_dump_json(),
            workflow_plan=plan,
        )
    )


__all__ = [
    "ASSET_TABLES",
    "PROJECT_OVERVIEW_FIELDS",
    "PROJECT_SETTINGS",
    "PatchProjectRequest",
    "PatchProjectResult",
    "RetryProjectMigrationResult",
    "patch_project",
    "retry_project_migration",
    "run_project_migration_retry",
]
