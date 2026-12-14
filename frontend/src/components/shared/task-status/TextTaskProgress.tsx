import { useTranslation } from "react-i18next";
import { cn } from "cn";
import { useNowTick } from "@/hooks/useNowTick";
import { formatTextTaskProgress, isTextTaskLongWait } from "@/utils/tasks/text-task-progress";
import type { TaskItem, TaskProgress } from "@/types";

export function TextTaskLongWaitHint({
  task,
  className,
}: {
  task: TaskItem;
  className?: string;
}) {
  const { t } = useTranslation("dashboard");
  const now = useNowTick();
  const showHint = isTextTaskLongWait(task, now);
  return (
    <span aria-live="polite" className={showHint ? cn("text-xs wrap-break-word text-muted-foreground", className) : "sr-only"}>
      {showHint && t("text_progress_long_wait_hint")}
    </span>
  );
}

export function TextTaskPhaseLabel({
  progress,
  fallback,
  className,
}: {
  progress?: TaskProgress;
  fallback: string;
  className: string;
}) {
  const { t } = useTranslation("dashboard");
  const counting = progress?.phase === "receiving" && !progress.thinking;
  const label = progress ? formatTextTaskProgress(progress, t) : fallback;
  return (
    <>
      <span role="status" className={counting ? "sr-only" : className}>
        {counting ? t("text_progress_receiving_phase") : label}
      </span>
      {counting && <span className={className}>{label}</span>}
    </>
  );
}
