"""项目资产路由共用的冲突提示。"""

from fastapi import HTTPException

from lib.project.asset_rename import AssetRenameFileCollisionError, AssetRenameHistoryCollisionError
from lib.project.asset_types import ProjectAssetNameConflictError, localize_asset_type
from server.http.i18n import Translator


def localize_project_asset_name_conflict(exc: ProjectAssetNameConflictError, translate: Translator) -> str:
    return translate(
        "project_asset_name_conflict",
        name=exc.name,
        requested_type=localize_asset_type(exc.requested_asset_type or exc.existing.asset_type, translate),
        existing_type=localize_asset_type(exc.existing.asset_type, translate),
        existing_name=exc.existing.name,
    )


def rename_collision_error(
    exc: AssetRenameFileCollisionError | AssetRenameHistoryCollisionError, translate: Translator
) -> HTTPException:
    if isinstance(exc, AssetRenameFileCollisionError):
        detail = translate("asset_rename_file_conflict", filename=exc.destination.name)
    else:
        detail = translate("asset_rename_history_conflict", name=exc.resource_id)
    return HTTPException(status_code=409, detail=detail)
