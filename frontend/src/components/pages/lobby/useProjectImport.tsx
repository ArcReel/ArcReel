import { useLayoutEffect, useRef, useState, type ChangeEvent, type ReactNode } from "react";
import { useLocation } from "wouter";
import { useTranslation } from "react-i18next";
import { API } from "@/api";
import { ArchiveDiagnosticsDialog } from "@/components/shared/project-diagnostics/ArchiveDiagnosticsDialog";
import { useAuthStore } from "@/stores/auth-store";
import { useAppStore } from "@/stores/app-store";
import { getProjectDisplayName } from "@/utils/projects/project-display";
import type { ImportConflictPolicy, ImportFailureDiagnostics } from "@/types";
import type { WorkflowMigrationReport } from "@/types/workflow";
import { invalidateProjectList, retryProjectList } from "./list-refresh";
import { ImportConflictDialog } from "./ImportConflictDialog";
import { ImportReportConfirmDialog, type PendingImportReport } from "./ImportReportConfirmDialog";

type ImportDiagnosticsState =
  | { source: "success"; diagnostics: ImportFailureDiagnostics; navigateTo: string | null }
  | { source: "failure"; diagnostics: ImportFailureDiagnostics };

type ImportError = Error & {
  status?: number;
  conflict_project_name?: string;
  confirmation_required?: boolean;
  migration_report?: WorkflowMigrationReport;
  migration_report_episodes?: { episode: number; title: string }[];
  diagnostics?: ImportFailureDiagnostics;
};

interface ImportAttempt {
  file: File;
  policy: ImportConflictPolicy;
  confirmReport: boolean;
}

function hasDiagnostics(diagnostics: ImportFailureDiagnostics | undefined): diagnostics is ImportFailureDiagnostics {
  return !!diagnostics && diagnostics.blocking.length + diagnostics.auto_fixable.length + diagnostics.warnings.length > 0;
}

export function useProjectImport({
  onPicked,
  projectPath = (name) => `/app/projects/${name}`,
}: {
  /** 选好文件、开始导入时调用；取消选择不触发。 */
  onPicked?: () => void;
  /** 导入成功后进入项目的地址，缺省为旧工作台。 */
  projectPath?: (projectName: string) => string;
} = {}): {
  importing: boolean;
  openPicker: () => void;
  element: ReactNode;
} {
  const { t } = useTranslation("dashboard");
  const [, navigate] = useLocation();
  const inputRef = useRef<HTMLInputElement>(null);
  const unmountAbortRef = useRef<AbortController | null>(null);
  useLayoutEffect(() => {
    const controller = new AbortController();
    unmountAbortRef.current = controller;
    return () => controller.abort();
  }, []);
  const [importing, setImporting] = useState(false);
  const [conflict, setConflict] = useState<{ attempt: ImportAttempt; projectName: string } | null>(null);
  const [reportConfirm, setReportConfirm] = useState<{ attempt: ImportAttempt; pending: PendingImportReport } | null>(
    null,
  );
  const [diagnostics, setDiagnostics] = useState<ImportDiagnosticsState | null>(null);

  const importFile = async (attempt: ImportAttempt) => {
    const { file, policy, confirmReport } = attempt;
    const leftSignal = unmountAbortRef.current?.signal;
    const { sessionVersion } = useAuthStore.getState();
    const { pushToast, pushNotification } = useAppStore.getState();
    setImporting(true);
    try {
      const result = await API.importProject(file, policy, { confirmReport });
      if (sessionVersion !== useAuthStore.getState().sessionVersion) return;
      const refreshed = await invalidateProjectList();
      if (sessionVersion !== useAuthStore.getState().sessionVersion) return;
      const left = leftSignal?.aborted ?? false;
      setConflict(null);
      setReportConfirm(null);
      const { auto_fixed: autoFixed, warnings } = result.diagnostics;
      const hasFindings = autoFixed.length > 0 || warnings.length > 0;
      const diagnostics = { blocking: [], auto_fixable: autoFixed, warnings };
      if (refreshed && refreshed !== "success") {
        pushNotification(t("project_list_refresh_failed", { name: result.project_name }), "warning", {
          scope: "global",
          action: { label: t("settings_back_lobby"), onClick: () => retryProjectList(navigate) },
        });
        if (hasFindings && !left) setDiagnostics({ source: "success", diagnostics, navigateTo: null });
        return;
      }

      const navigateTo = projectPath(result.project_name);
      if (!hasFindings && !left) {
        navigate(navigateTo);
        return;
      }
      const title = getProjectDisplayName(result.project.title, t("untitled_project"));
      const text =
        autoFixed.length > 0
          ? t("import_auto_fixed", { title, count: autoFixed.length })
          : t("lobby_import_succeeded", { title });
      if (left) {
        pushNotification(text, "success", {
          scope: "global",
          action: { label: t("lobby_import_open_project"), onClick: () => navigate(navigateTo) },
        });
        return;
      }
      pushToast(text, "success");
      setDiagnostics({ source: "success", diagnostics, navigateTo });
    } catch (err) {
      if (sessionVersion !== useAuthStore.getState().sessionVersion) return;
      const error = err as ImportError;
      const left = leftSignal?.aborted ?? false;
      if (error.status === 409 && error.confirmation_required && error.migration_report && !confirmReport) {
        if (left) {
          pushNotification(t("lobby_import_confirm_left"), "warning", { scope: "global" });
          return;
        }
        setReportConfirm({
          attempt,
          pending: { report: error.migration_report, episodes: error.migration_report_episodes ?? [] },
        });
        return;
      }
      if (error.status === 409 && error.conflict_project_name && policy === "prompt" && left) {
        pushNotification(t("lobby_import_conflict_left", { name: error.conflict_project_name }), "warning", { scope: "global" });
        return;
      }
      if (left) {
        pushNotification(t("lobby_import_failed_left", { message: error.message }), "error", { scope: "global" });
        return;
      }
      setReportConfirm(null);
      if (error.status === 409 && error.conflict_project_name && policy === "prompt") {
        setConflict({ attempt, projectName: error.conflict_project_name });
        return;
      }
      setConflict(null);
      if (hasDiagnostics(error.diagnostics)) {
        setDiagnostics({ source: "failure", diagnostics: error.diagnostics });
      } else {
        pushToast(t("lobby_import_failed", { message: error.message }), "error");
      }
    } finally {
      setImporting(false);
    }
  };

  const handleFile = (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    onPicked?.();
    void importFile({ file, policy: "prompt", confirmReport: false });
  };

  const element = (
    <>
      <input
        ref={inputRef}
        type="file"
        accept=".zip,application/zip"
        aria-label={t("import_project_file_aria")}
        onChange={handleFile}
        className="hidden"
      />
      <ImportReportConfirmDialog
        pending={reportConfirm?.pending ?? null}
        importing={importing}
        onConfirm={() => {
          if (reportConfirm) void importFile({ ...reportConfirm.attempt, confirmReport: true });
        }}
        onCancel={() => setReportConfirm(null)}
      />
      <ImportConflictDialog
        projectName={conflict?.projectName ?? null}
        importing={importing}
        onResolve={(policy) => {
          if (conflict) void importFile({ ...conflict.attempt, policy });
        }}
        onCancel={() => setConflict(null)}
      />
      {diagnostics && (
        <ArchiveDiagnosticsDialog
          title={t(diagnostics.source === "failure" ? "import_failure_diagnostics" : "import_diagnostics")}
          description={t(
            diagnostics.source === "failure" ? "import_failure_with_diagnostics" : "import_success_with_diagnostics",
          )}
          sections={[
            {
              key: "blocking",
              title: t("blocking_issues"),
              severity: "blocking",
              items: diagnostics.diagnostics.blocking,
            },
            {
              key: "auto_fixed",
              title: t("auto_fixed_issues"),
              severity: "auto_fixed",
              items: diagnostics.diagnostics.auto_fixable,
            },
            {
              key: "warnings",
              title: t("diagnostics_warnings"),
              severity: "warnings",
              items: diagnostics.diagnostics.warnings,
            },
          ]}
          onClose={() => {
            const target = diagnostics.source === "success" ? diagnostics.navigateTo : null;
            setDiagnostics(null);
            if (target) navigate(target);
          }}
        />
      )}
    </>
  );

  return { importing, openPicker: () => inputRef.current?.click(), element };
}
