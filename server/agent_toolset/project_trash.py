"""项目回收站工具的声明：删除未引用文件或历史版本（只进回收站）、列出与恢复删除记录（ADR 0024）。"""

from server.agent_toolset.declaration import BLOCKED, Exempt, ToolDeclaration, ToolRisk
from server.services.project.trash_service import (
    DeleteProjectFileRequest,
    RestoreTrashRecordRequest,
    delete_project_file,
    delete_project_file_summary,
    list_trash_records,
    restore_trash_record,
    restore_trash_record_summary,
)
from server.services.runtime import NoArguments

DELETE_PROJECT_FILE = ToolDeclaration(
    name="delete_project_file",
    risk=ToolRisk.DESTRUCTIVE,
    description=(
        "将项目素材（传 relative_path）、未引用文件或非当前历史版本移入项目回收站（30 天内可用 restore_trash_record 恢复；仅在创作者明确要求时删除）。"
        "被引用文件或当前版本会被拒绝；彻底删除仅限 Web「项目设置 → 项目文件」。"
    ),
    request_model=DeleteProjectFileRequest,
    migration=BLOCKED,
    domain_key="delete_project_file",
    handler=delete_project_file,
    summary=delete_project_file_summary,
)

LIST_TRASH_RECORDS = ToolDeclaration(
    name="list_trash_records",
    risk=ToolRisk.READ_ONLY,
    description="列出项目回收站删除记录（id、被删对象、原路径、origin、大小与保留天数），新的在前。只读。",
    request_model=NoArguments,
    migration=Exempt("只读：删除记录在项目私有区，不读写产物清单、不签发写入凭据；迁移失败时仍须可查。"),
    domain_key="trash_records",
    handler=list_trash_records,
)

RESTORE_TRASH_RECORD = ToolDeclaration(
    name="restore_trash_record",
    risk=ToolRisk.EDIT,
    description="恢复一条回收站删除记录（只新增不覆盖：路径被占时按历史版本加回或自动换名）。",
    request_model=RestoreTrashRecordRequest,
    migration=BLOCKED,
    domain_key="restore_trash_record",
    handler=restore_trash_record,
    summary=restore_trash_record_summary,
)

PROJECT_TRASH_TOOLS = (DELETE_PROJECT_FILE, LIST_TRASH_RECORDS, RESTORE_TRASH_RECORD)

__all__ = ["DELETE_PROJECT_FILE", "LIST_TRASH_RECORDS", "PROJECT_TRASH_TOOLS", "RESTORE_TRASH_RECORD"]
