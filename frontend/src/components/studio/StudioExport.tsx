import { lazy, Suspense } from "react";
import { useTranslation } from "react-i18next";
import { Download } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useEditSession } from "./edit/edit-session";
import { useStudio } from "./studio-context";
import { useStudioStore } from "./studio-store";

const ExportCompositionDialog = lazy(() => import("./edit/ExportCompositionDialog"));

export function StudioExport() {
  const { exportRevision: revision, timeline } = useEditSession();
  const { t } = useTranslation("dashboard");
  const { location } = useStudio();
  const { project, episode, selection } = location;
  const id = selection && "timeline_id" in selection ? selection.timeline_id : null;
  // 返回点保留打开时的修订。同集刷新会短暂撤回导出许可，不能据此关闭弹窗。
  const key = JSON.stringify(["export", project, episode, selection]);
  const opened = useStudioStore((s) => s.viewState.export as { key: string; revision: number } | null);
  const close = () => useStudioStore.getState().setViewState("export", null);
  const blocked = revision === null || !episode || !id || id !== timeline?.id;
  return (
    <div data-studio-mount="export">
      <Button size="sm" disabled={blocked} title={blocked ? t("edit_draft_leave_title") : undefined} onClick={() => { if (!blocked) useStudioStore.getState().setViewState("export", { key, revision }); }}>
        <Download aria-hidden />{t("common:export")}
      </Button>
      {opened?.key === key && episode && id && <Suspense fallback={null}><ExportCompositionDialog key={key} project={project} episode={episode} id={id}
        revision={opened.revision} close={close} /></Suspense>}
    </div>
  );
}
