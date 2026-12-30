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
from lib.project.asset_derivatives import derivative_artifact_id
from lib.project.asset_types import ASSET_SPECS, resolve_asset_type
from lib.project.project_migration_failure import load_migration_failure
from lib.project.project_migrations import migrate_project_with_verdict
from lib.speech.narration_config import NarrationConfigError
from server.services.assets.asset_sheets import keep_edited_sheets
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

PROJECT_OVERVIEW_FIELDS = ("synopsis", "genre", "theme", "world_setting")


def _zh(key: str, **kwargs: Any) -> str:
    return i18n_message(key, "zh", **kwargs)


class PatchProjectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    settings: dict[str, Any] | None = Field(
        default=None,
        description=(
            f"创作与模型设置的顶层字段映射，可写字段 {list(PROJECT_SETTINGS)}。"
            "narration_delivery 可独立切换。audio_backend 创建或切换项目配音覆盖，"
            "可同时传 narration_voice、narration_speed 与 narration_direction。单独传 audio_backend: null 恢复跟随全局。"
        ),
    )
    overview: dict[str, Any] | None = Field(
        default=None,
        description=(
            f"故事设定字段映射，键须在白名单 {list(PROJECT_OVERVIEW_FIELDS)} 内；只更新传入字段，概述不存在时创建"
        ),
    )

    @model_validator(mode="after")
    def _validate_shape(self) -> PatchProjectRequest:
        if (self.settings is None) == (self.overview is None):
            raise ValueError("settings 和 overview 必须且只能提供一个")
        if self.settings is not None and not self.settings:
            raise ValueError("settings 必须是非空 { 字段名: 值 } 映射")
        if self.overview is not None and not self.overview:
            raise ValueError("overview 必须是非空 { 字段名: 值 } 映射")
        return self


class DerivativeEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    description: str = Field(description="相对本体的变化，如角色的服饰、发型或场景的机位、区域、光照、时段。")


class AssetEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    description: str = Field(default="", description="资产的完整视觉描述，用于生成设定图。省略保留已有描述。")
    aliases: list[str] = Field(default_factory=list, description="角色、场景或道具的别名列表。传空列表清空别名。")
    voice_style: str = Field(default="", description="仅角色。描述音色、语速与说话习惯，不填音频文件路径。")
    derivatives: dict[str, DerivativeEntry] = Field(
        default_factory=dict,
        description="角色用造型名、场景用变体名为键，新增或更新变化描述。保留未提及的衍生和已有图片。",
    )
    selling_points: list[str] = Field(
        default_factory=list, description="仅商品。按展示顺序列出商品卖点，传空列表清空。"
    )


class UpsertProjectAssetsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    keep_existing_images: bool = Field(
        default=False, strict=True, description="同步沿用本次填写描述的资产和衍生的现有设定图。"
    )
    table: Literal["characters", "scenes", "props", "products"] = Field(
        description="本批要登记或更新的资产表，分别对应角色、场景、道具、商品。角色造型与场景变体写在本体的 derivatives 中。"
    )
    entries: dict[str, AssetEntry] = Field(
        min_length=1,
        description='以资产名为键的对象映射（非数组），如 {"林夕": {"description": "..."}}；已有名称仅合并传入字段。',
    )

    @model_validator(mode="after")
    def validate_entries(self) -> UpsertProjectAssetsRequest:
        writable = ASSET_SPECS[resolve_asset_type(self.table)].agent_writable_fields
        for name, entry in self.entries.items():
            if not entry.model_fields_set:
                raise ValueError(f"{name} 至少提供一个可写字段（{sorted(writable)}）")
            if invalid := entry.model_fields_set - writable:
                raise ValueError(f"{self.table} 不支持字段 {sorted(invalid)}；该表仅支持 {sorted(writable)}")
        return self


class PatchProjectResult(ToolMessage):
    operation: Literal["assets", "settings", "overview"]
    changes: dict[str, Any]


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
    parts = []
    if added:
        parts.append(f"新增 {len(added)} 个: {', '.join(added)}")
    if merged:
        parts.append(f"合并改字段 {len(merged)} 个: {', '.join(merged)}")
    return f"{table}: {'; '.join(parts) or '无变更'}"


async def upsert_project_assets(
    request: ToolRequest[UpsertProjectAssetsRequest],
    scope: ProjectScope,
    caller: CallerContext,
    services: Services,
) -> ToolOutcome[PatchProjectResult]:
    value = request.value
    entries = {name: entry.model_dump(exclude_unset=True) for name, entry in value.entries.items()}

    def keep(_project_file: Path) -> None:
        names = {name for name, fields in entries.items() if "description" in fields}
        names.update(
            derivative_artifact_id(name.strip(), look.strip())
            for name, fields in entries.items()
            for look in fields.get("derivatives", {})
        )
        if names:
            keep_edited_sheets(
                services.projects, scope.project_name, resolve_asset_type(value.table), names, source=caller.source
            )

    try:
        changes = await run_sync_transaction(
            services.projects.upsert_assets,
            scope.project_name,
            value.table,
            entries,
            on_commit=keep if value.keep_existing_images else None,
        )
    except ApiError as exc:
        return ToolOutcome(problem=ToolProblem("invalid_request", _zh(exc.key, **exc.params)))
    except ValueError as exc:
        return ToolOutcome(problem=ToolProblem("invalid_request", str(exc)))
    except Exception as exc:
        return ToolOutcome(problem=unexpected_problem("upsert_project_assets", exc))
    return ToolOutcome(
        value=PatchProjectResult(message=_format_upsert(value.table, changes), operation="assets", changes=changes)
    )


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
        assert value.settings is not None
        coerced = {}
        for key, field_value in value.settings.items():
            if key not in PROJECT_SETTINGS:
                raise ValueError(f"settings 字段 {key!r} 不在白名单 {list(PROJECT_SETTINGS)} 内")
            coerced[key] = coerce_project_setting_value(key, field_value)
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
    """Run the project migration chain."""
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
) -> ToolOutcome[ToolMessage]:
    project_dir = await asyncio.to_thread(services.projects.get_project_path, scope.project_name)
    if problem := await run_project_migration_retry(project_dir):
        return ToolOutcome(problem=problem)
    return ToolOutcome(value=ToolMessage(message="✅ 数据升级已完成，项目解除阻断。"))


__all__ = [
    "PROJECT_OVERVIEW_FIELDS",
    "PROJECT_SETTINGS",
    "PatchProjectRequest",
    "PatchProjectResult",
    "UpsertProjectAssetsRequest",
    "patch_project",
    "retry_project_migration",
    "run_project_migration_retry",
    "upsert_project_assets",
]
