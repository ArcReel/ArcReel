import { useState } from "react";
import { useTranslation } from "react-i18next";
import { FileText, Loader2 } from "lucide-react";

import { API } from "@/api";
import { refreshAfterWrite } from "@/components/canvas/shared/refreshAfterWrite";
import { MigrationReportContent } from "@/components/shared/project-diagnostics/MigrationReportContent";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogBody,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import type { WorkflowMigrationReport } from "@/types/workflow";
import { errMsg } from "@/utils/async";
import type { EpisodeLedger } from "@/utils/episode-display";

export function MigrationReportNotice({
  projectName,
  report,
  episodes,
}: {
  projectName: string;
  report: WorkflowMigrationReport;
  episodes: EpisodeLedger;
}) {
  const { t } = useTranslation(["dashboard", "common"]);
  const [open, setOpen] = useState(false);
  const [dismissing, setDismissing] = useState(false);
  const [dismissedAt, setDismissedAt] = useState<string | null>(null);

  if (dismissedAt === report.migrated_at) return null;
  const count = report.adjusted.length + report.skipped.length;
  if (count === 0) return null;
  const label = t("dashboard:migration_report_notice", { count });

  const dismiss = async () => {
    if (dismissing) return;
    setDismissing(true);
    try {
      const { acknowledged } = await API.acknowledgeMigrationReport(projectName, report.migrated_at);
      setOpen(false);
      if (acknowledged) setDismissedAt(report.migrated_at);
      if (useProjectsStore.getState().currentProjectName === projectName) await refreshAfterWrite(projectName, t);
    } catch (err) {
      useAppStore.getState().pushToast(t("dashboard:migration_report_dismiss_failed", { message: errMsg(err) }), "error");
    } finally {
      setDismissing(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger
        render={<Button variant="secondary" size="sm" className="text-primary" />}
        aria-label={label}
        title={label}
      >
        <FileText aria-hidden />
        <span className="hidden @xs/header:inline">{t("dashboard:migration_report_action")}</span>
        <span className="tabular-nums">{count}</span>
      </DialogTrigger>
      <DialogContent size="lg" showCloseButton={false}>
        <DialogHeader>
          <DialogTitle>{t("dashboard:migration_report_title")}</DialogTitle>
          <DialogDescription>{t("dashboard:migration_report_description")}</DialogDescription>
        </DialogHeader>
        <DialogBody tabIndex={0} role="region" aria-label={t("dashboard:migration_report_title")}>
          <MigrationReportContent report={report} episodes={episodes} />
        </DialogBody>
        <DialogFooter>
          <Button variant="outline" disabled={dismissing} onClick={() => void dismiss()}>
            {dismissing && <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" />}
            {t("dashboard:migration_report_acknowledge")}
          </Button>
          <DialogClose render={<Button />}>{t("common:close")}</DialogClose>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
