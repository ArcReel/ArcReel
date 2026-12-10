import { useCallback, useRef, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { API } from "@/api";
import { ArchiveDiagnosticsDialog } from "@/components/shared/project-diagnostics/ArchiveDiagnosticsDialog";
import { useAppStore } from "@/stores/app-store";
import { errMsg } from "@/utils/async";
import { triggerBrowserDownload } from "@/utils/download";
import type { ExportDiagnostics } from "@/types";
import { ExportScopeDialog, type ExportScope } from "./ExportScopeDialog";

interface ProjectExportOptions {
  editViewEpisode?: { episode: number; name: string } | null;
  onOpenEditView?: (episode: number) => void;
}

interface ProjectExport {
  open: (projectName: string) => void;
  close: () => void;
  exporting: string | null;
  exportingProjects: ReadonlyMap<string, number>;
  isExporting: (projectName: string) => boolean;
  element: ReactNode;
}

export function useProjectExport({ editViewEpisode, onOpenEditView }: ProjectExportOptions = {}): ProjectExport {
  const { t } = useTranslation("dashboard");
  const [target, setTarget] = useState<string | null>(null);
  const [exportingCounts, setExportingCounts] = useState(() => new Map<string, number>());
  const exportingCountsRef = useRef(exportingCounts);
  const [diagnostics, setDiagnostics] = useState<ExportDiagnostics | null>(null);

  const close = useCallback(() => setTarget(null), []);
  const isExporting = useCallback((projectName: string) => (exportingCountsRef.current.get(projectName) ?? 0) > 0, []);

  const exportProject = async (projectName: string, scope: ExportScope) => {
    setTarget(null);
    const started = new Map(exportingCountsRef.current);
    started.set(projectName, (started.get(projectName) ?? 0) + 1);
    exportingCountsRef.current = started;
    setExportingCounts(started);
    try {
      const { download_token, diagnostics: found } = await API.requestExportToken(projectName, scope);
      triggerBrowserDownload(API.getExportDownloadUrl(projectName, download_token, scope));
      const count = found.blocking.length + found.auto_fixed.length + found.warnings.length;
      if (count > 0) {
        setDiagnostics(found);
        useAppStore.getState().pushToast(t("project_zip_download_started_with_diagnostics", { count }), "warning");
      }
    } catch (err) {
      useAppStore.getState().pushNotification(t("export_failed", { message: errMsg(err) }), "error");
    } finally {
      const finished = new Map(exportingCountsRef.current);
      const remaining = (finished.get(projectName) ?? 1) - 1;
      if (remaining > 0) finished.set(projectName, remaining);
      else finished.delete(projectName);
      exportingCountsRef.current = finished;
      setExportingCounts(finished);
    }
  };

  const element = (
    <>
      <ExportScopeDialog
        open={target !== null}
        onClose={() => setTarget(null)}
        onSelect={(scope) => {
          if (target) void exportProject(target, scope);
        }}
        editViewEpisode={editViewEpisode}
        onOpenEditView={
          onOpenEditView &&
          ((episode) => {
            setTarget(null);
            onOpenEditView(episode);
          })
        }
      />
      {diagnostics && (
        <ArchiveDiagnosticsDialog
          title={t("export_diagnostics_title")}
          description={t("export_diagnostics_description")}
          sections={[
            { key: "blocking", title: t("diagnostics_blocking"), severity: "blocking", items: diagnostics.blocking },
            { key: "auto_fixed", title: t("diagnostics_auto_fixed"), severity: "auto_fixed", items: diagnostics.auto_fixed },
            { key: "warnings", title: t("diagnostics_warnings"), severity: "warnings", items: diagnostics.warnings },
          ]}
          onClose={() => setDiagnostics(null)}
        />
      )}
    </>
  );

  return {
    open: setTarget,
    close,
    exporting: exportingCounts.keys().next().value ?? null,
    exportingProjects: exportingCounts,
    isExporting,
    element,
  };
}
