import { useRef, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { API } from "@/api";
import { errMsg } from "@/utils/async";
import { useAppStore } from "@/stores/app-store";
import { useAuthStore } from "@/stores/auth-store";
import { useProjectBackup } from "../shared/useProjectBackup";
import type { ProjectSummary } from "@/types";
import type { ProjectCardActions, ProjectOperation } from "./LobbyProjectCard";
import { invalidateProjectList } from "./model/list-refresh";
import { DeleteProjectDialog, RenameProjectDialog } from "./ProjectArchiveDialogs";

/**
 * 项目卡片的管理操作：重命名、导出备份、删除与迁移重试。同一项目同时只允许一项操作，
 * 导出进行中不重试迁移。大厅只管卡片与列表，弹窗与导出状态都在这里。
 */
export function useProjectCardActions(): {
  actions: ProjectCardActions;
  operations: ReadonlyMap<string, ProjectOperation>;
  exportingProjects: ReadonlyMap<string, number>;
  element: ReactNode;
} {
  const { t } = useTranslation("common");
  const session = useAuthStore((state) => state.sessionVersion);
  const [renaming, setRenaming] = useState<ProjectSummary | null>(null);
  const [deleting, setDeleting] = useState<ProjectSummary | null>(null);
  const projectExport = useProjectBackup();
  const exportTarget = useRef<string | null>(null);
  const [operations, setOperations] = useState(() => new Map<string, ProjectOperation>());
  const activeOperations = useRef(operations);

  function startOperation(name: string, operation: ProjectOperation) {
    if (activeOperations.current.has(name)) return false;
    const next = new Map(activeOperations.current).set(name, operation);
    activeOperations.current = next;
    setOperations(next);
    return true;
  }

  function finishOperation(name: string) {
    const next = new Map(activeOperations.current);
    next.delete(name);
    activeOperations.current = next;
    setOperations(next);
  }

  async function reload() {
    if (session !== useAuthStore.getState().sessionVersion) return;
    const result = await invalidateProjectList();
    if (result === "failed" && session === useAuthStore.getState().sessionVersion) {
      useAppStore.getState().pushToast(t("write_refresh_failed"), "warning");
    }
  }

  const actions: ProjectCardActions = {
    onRename: (project) => {
      if (!activeOperations.current.has(project.name)) setRenaming(project);
    },
    async onDuplicate({ name }) {
      if (!startOperation(name, "duplicate")) return;
      try {
        const result = await API.duplicateProject(name);
        if (session !== useAuthStore.getState().sessionVersion) return;
        const warnings = [...result.diagnostics.auto_fixed, ...result.diagnostics.warnings];
        useAppStore.getState().pushToast(
          [t("dashboard:lobby_duplicated", { name: result.name }), ...warnings.map(item => item.message)].join(" · "),
          warnings.length ? "warning" : "success",
        );
        await reload();
      } catch (error) {
        if (session === useAuthStore.getState().sessionVersion) useAppStore.getState().pushToast(errMsg(error), "error");
      } finally {
        finishOperation(name);
      }
    },
    onExport: (project) => {
      if (activeOperations.current.has(project.name)) return;
      exportTarget.current = project.name;
      projectExport.open(project.name);
    },
    onDelete: (project) => {
      if (!activeOperations.current.has(project.name)) setDeleting(project);
    },
    onStartRetry: (name) => {
      if (projectExport.isExporting(name) || !startOperation(name, "retry")) return false;
      if (exportTarget.current === name) projectExport.close();
      return true;
    },
    onFinish: finishOperation,
    async onRepaired() {
      if (session !== useAuthStore.getState().sessionVersion) return "cancelled";
      return (await invalidateProjectList("repair")) ?? "cancelled";
    },
  };

  const element = (
    <>
      {projectExport.element}
      <RenameProjectDialog
        project={renaming}
        operation={renaming ? operations.get(renaming.name) : undefined}
        onStart={(name) => startOperation(name, "rename")}
        onFinish={finishOperation}
        onClose={() => setRenaming(null)}
        onDone={reload}
      />
      <DeleteProjectDialog
        project={deleting}
        operation={deleting ? operations.get(deleting.name) : undefined}
        onStart={(name) => startOperation(name, "delete")}
        onFinish={finishOperation}
        onClose={() => setDeleting(null)}
        onDone={reload}
      />
    </>
  );

  return { actions, operations, exportingProjects: projectExport.exportingProjects, element };
}
