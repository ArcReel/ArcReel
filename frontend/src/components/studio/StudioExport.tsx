import { lazy, Suspense, useState } from "react";
import { useTranslation } from "react-i18next";
import { Download } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useEditSession } from "./edit/edit-session";
import { useStudio } from "./studio-context";
import { useStudioStore } from "./studio-store";

const ExportCompositionDialog = lazy(() => import("./edit/ExportCompositionDialog"));

interface MountedExport {
  key: string;
  project: string;
  episode: number;
  id: string;
  revision: number;
}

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
  const isOpen = opened?.key === key && !!episode && !!id;
  const [mounted, setMounted] = useState<MountedExport | null>(null);
  if (isOpen && opened && episode && id && (mounted?.key !== key || mounted.revision !== opened.revision)) {
    setMounted({ key, project, episode, id, revision: opened.revision });
  }
  const target = isOpen && opened && episode && id ? { key, project, episode, id, revision: opened.revision } : mounted;
  return (
    <div data-studio-mount="export">
      <Button size="sm" disabled={blocked} title={blocked ? t("edit_draft_leave_title") : undefined} onClick={() => { if (!blocked) useStudioStore.getState().setViewState("export", { key, revision }); }}>
        <Download aria-hidden />{t("common:export")}
      </Button>
      {target && (
        <Suspense fallback={null}>
          <ExportCompositionDialog
            key={target.key}
            open={isOpen}
            project={target.project}
            episode={target.episode}
            id={target.id}
            revision={target.revision}
            close={close}
            onClosed={() => setMounted(null)}
          />
        </Suspense>
      )}
    </div>
  );
}
