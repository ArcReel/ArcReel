import { lazy, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Cuboid } from "lucide-react";
import type { CompositionRef, DirectorShot } from "@/api/director";
import { LazyBoundary } from "@/components/shared/LazyBoundary";
import { useConfirmLeave } from "@/components/shared/edit-unit/LeaveGuard";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { useDemoWorkbench } from "@/onboarding/use-demo-workbench";
import { useProjectsStore } from "@/stores/projects-store";
import { isResourceBusy, useActiveResourceIds } from "@/stores/tasks-store";
import { gridStoryboardEnabled, normalizeRoute } from "@/utils/generation-mode";
import { getScriptItemId, getScriptItems, type EditorContentMode } from "@/utils/script-shape";
import type { ShotAssets } from "./ObjectTree";
import { CompositionCard } from "./CompositionCard";

const DirectorWorkspace = lazy(() => import("./DirectorWorkspace"));

interface LauncherProps extends DirectorShot, ShotAssets {
  scriptFile: string;
  contentMode: EditorContentMode;
  applied?: CompositionRef | null;
  beforeOpen: () => Promise<boolean>;
  readOnly: boolean;
  disabled: boolean;
  dirty: boolean;
  onSubmitting: (busy: boolean) => void;
}

export function DirectorLauncher({
  projectName, episode, resourceId, scriptFile, contentMode, sceneNames, propNames,
  applied, beforeOpen, readOnly, disabled, dirty, onSubmitting,
}: LauncherProps) {
  const { t } = useTranslation("dashboard");
  const [open, setOpen] = useState(false);
  const [preparing, setPreparing] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const confirmLeave = useConfirmLeave();
  const project = useProjectsStore((s) => s.currentProjectData);
  const script = useProjectsStore((s) => s.currentScripts[scriptFile]);
  const busy = useActiveResourceIds("storyboard", projectName).has(resourceId);
  const writable = !useDemoWorkbench() && !readOnly;
  const supported = contentMode !== "ad" && normalizeRoute(project?.generation_mode) === "storyboard" && !gridStoryboardEnabled(project);
  const enabled = writable && supported && import.meta.env.VITE_DIRECTOR_ENABLED !== "0";
  if (!enabled && !applied) return null;
  const items = getScriptItems(script, contentMode);
  const index = items.findIndex((item) => getScriptItemId(item, contentMode) === resourceId);
  const previousId = index > 0 ? getScriptItemId(items[index - 1], contentMode) : undefined;
  const seconds = items[index]?.duration_seconds;
  const shot = { projectName, episode, resourceId };
  const launch = async () => {
    if (disabled || busy || preparing) return;
    setPreparing(true);
    try {
      if (await beforeOpen() && !isResourceBusy("storyboard", projectName, resourceId)) setOpen(true);
    } finally {
      setPreparing(false);
    }
  };
  return (
    <>
      {enabled && (
        <Button ref={trigger} size="sm" variant="outline" className="self-start" aria-haspopup="dialog"
          disabled={disabled || busy || preparing} onClick={() => void launch()}>
          <Cuboid aria-hidden />{t(dirty ? "director_save_open" : "director_title")}
        </Button>
      )}
      {applied && (
        <CompositionCard key={`${applied.scene_digest}:${applied.image_digest}`} shot={shot} applied={applied}
          disabled={disabled || busy || preparing} canRemove={writable && supported}
          beforeRemove={beforeOpen} onSubmitting={onSubmitting} />
      )}
      <Dialog open={open} onOpenChange={(next) => {
        if (!next) confirmLeave(() => setOpen(false));
      }}>
        <DialogContent size="viewer" finalFocus={trigger} className="@container w-dvw max-w-none">
          <DialogHeader>
            <DialogTitle>{t("director_title")} · {resourceId}</DialogTitle>
          </DialogHeader>
          {open && <LazyBoundary variant="pane">
            <DirectorWorkspace shot={shot} previousId={previousId} readOnly={!enabled} busy={busy || disabled}
              shotDurationMs={seconds && seconds > 0 ? Math.round(seconds * 1000) : undefined}
              references={{ projectName, sceneNames, propNames }} />
          </LazyBoundary>}
        </DialogContent>
      </Dialog>
    </>
  );
}
