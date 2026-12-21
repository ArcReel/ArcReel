import { ROUTE_APP_ASSETS } from "@/app-routes";
import { useAppStore } from "@/stores/app-store";
import { errMsg } from "@/utils/async";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { useLocation } from "wouter";
import { ListChecks, LocateFixed, X } from "lucide-react";
import { cn } from "cn";
import { TaskElapsedReadout } from "@/components/shared/task-status/TaskElapsedReadout";
import { TextTaskPhaseLabel } from "@/components/shared/task-status/TextTaskProgress";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTitle, PopoverTrigger } from "@/components/ui/popover";
import { CancelConfirmDialog } from "@/components/studio/shared/CancelConfirmDialog";
import { useTaskCancellation } from "@/components/studio/shared/use-task-cancellation";
import { useProjectsStore } from "@/stores/projects-store";
import { useTasksStore } from "@/stores/tasks-store";
import type { FocusTarget, TaskItem } from "@/types";
import { buildTaskTarget, episodeNumberFromScriptFile, episodeNumberFromTaskResource, providerReasonOf } from "@/utils/tasks/task-target";
import { buildStudioPath, resolveStudioFocus, studioProjectPath } from "../studio-location";
import type { StudioContextValue } from "../studio-context";

const GROUPS = {
  running: "tool_task_status_in_progress",
  queued: "queued_status",
  failed: "usage_status_failed",
  succeeded: "tool_task_status_completed",
} as const;

type Scope = { project: string; rail: boolean; openFocus: StudioContextValue["openFocus"] }
  | { labels?: ReadonlyMap<string, string> };

export function TaskCenterPopover(props: Scope) {
  const { t } = useTranslation("dashboard");
  const [open, setOpen] = useState(false);
  const { running, queued } = useTasksStore((s) => s.stats);
  const pending = running + queued;
  const global = !("project" in props);
  const compact = global || props.rail;
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger
        data-testid={global ? "lobby-tasks" : "studio-tasks"}
        aria-label={compact && pending ? `${t("studio_tasks")} · ${pending}` : t("studio_tasks")}
        title={t("studio_tasks")}
        className={cn("sg-press relative flex min-h-9 shrink-0 items-center justify-center gap-2 rounded-xl px-2 text-sm transition-transform duration-150 hover:bg-muted aria-expanded:bg-accent",
          !global && "w-full")}>
        <ListChecks aria-hidden className="size-4" />
        {!compact && <span className="flex-1 text-left">{t("studio_tasks")}</span>}
        {pending > 0 && !global && props.rail ? <span aria-hidden className="absolute top-1 right-1 size-1.5 rounded-full bg-primary" /> :
          pending > 0 && <span className={cn("rounded-full bg-primary px-1.5 text-xs font-semibold text-primary-foreground tabular-nums",
          compact && "absolute -top-0.5 right-0")}>{pending}</span>}
      </PopoverTrigger>
      <PopoverContent side={global ? "bottom" : "right"} align="end" sideOffset={10}
        className="glass-surface max-h-[min(72dvh,var(--available-height))] w-[29rem] max-w-[90vw] gap-0 overflow-hidden rounded-[1.125rem] p-0"
        data-testid={global ? "lobby-tasks-popover" : "studio-tasks-popover"}>
        <div className="flex shrink-0 items-center gap-3 border-b px-4 py-3">
          <PopoverTitle className="text-base font-semibold">{t("studio_task_recent")}</PopoverTitle>
          <span className="flex-1 text-xs text-muted-foreground tabular-nums">{t("studio_tasks_summary", { running, queued })}</span>
          <Button variant="ghost" size="icon-sm" aria-label={t("common:close")} onClick={() => setOpen(false)}><X /></Button>
        </div>
        {open && <TaskGroups scope={props} close={() => setOpen(false)} />}
      </PopoverContent>
    </Popover>
  );
}

function TaskGroups({ scope, close }: { scope: Scope; close: () => void }) {
  const { t } = useTranslation("dashboard");
  const [, navigate] = useLocation();
  const project = "project" in scope ? scope.project : null;
  const data = useProjectsStore((s) => project && s.currentProjectName === project ? s.currentProjectData : null);
  // The refresh owner combines listTasks with the complete active snapshot. A busy queue can outlive the recent page.
  const rows = useTasksStore((s) => s.rowsById);
  const recent = useTasksStore((s) => s.recentTaskIds);
  const progress = useTasksStore((s) => s.progressById);
  const active = useTasksStore((s) => s.activeTaskIds);
  const refresh = useTasksStore((s) => s.refreshTasks);
  const connected = useTasksStore((s) => s.connected);
  const truncated = useTasksStore((s) => s.activeTruncated);
  const cancel = useTaskCancellation(project, refresh);
  const tasks: TaskItem[] = [];
  for (const id of new Set([...active, ...recent])) {
    const task = rows.get(id);
    if (task && task.status !== "cancelled" && (!project || task.project_name === project)) tasks.push(task);
  }

  function locate(task: TaskItem, target: FocusTarget | null) {
    close();
    if (task.scope_kind === "global") return navigate(ROUTE_APP_ASSETS);
    const stage = task.media_type === "render" ? "edit" : task.task_type === "grid" ? "shots" : "script";
    if ("project" in scope) {
      if (target?.kind === "episode") scope.openFocus(target, stage);
      else if (target) scope.openFocus(target);
      return;
    }
    if (!target) return navigate(studioProjectPath(task.project_name));
    const next = resolveStudioFocus(target, {
      project: task.project_name, view: "workbench", episode: task.episode ?? null, stage,
      selection: null, session: null, approvalId: null, settingsTab: null,
    });
    navigate(buildStudioPath(next));
  }

  return (
    <>
      <div className="relative min-h-0 overflow-y-auto p-2">
        {!connected && <div role="status" className="flex items-center justify-between p-2 text-muted-foreground">
          {t("usage_load_failed")}<Button variant="ghost" size="sm" onClick={() => void refresh()}>{t("common:retry")}</Button>
        </div>}
        {truncated && <p role="status" className="p-2 text-xs text-warn">{t("usage_active_incomplete")}</p>}
        {connected && !tasks.length && <p className="p-6 text-center text-muted-foreground">{t("studio_tasks_empty")}</p>}
        {Object.entries(GROUPS).map(([status, label]) => {
          const group = tasks.filter((task) => task.status === status);
          if (!group.length) return null;
          return (
            <section key={status} className="mb-2 last:mb-0">
              <div className="flex min-h-9 items-center justify-between px-2">
                <h3 className="sg-status" data-pill="" data-state={status}>{t(label)} · {group.length}</h3>
                {status === "queued" && project && <Button variant="ghost" size="xs" disabled={cancel.cancelling}
                  onClick={() => void cancel.requestAll(project)}>{t("usage_cancel_all")}</Button>}
              </div>
              {group.map((task) => {
                const spec = task.payload.spec;
                const prompt = spec && typeof spec === "object" && "prompt" in spec && typeof spec.prompt === "string" ? spec.prompt : null;
                const episode = task.scope_kind === "global" ? null : task.episode ?? episodeNumberFromTaskResource(task.resource_id) ?? episodeNumberFromScriptFile(task.script_file);
                const target = task.scope_kind === "global" ? null : buildTaskTarget(task, data) ?? (episode ? { kind: "episode", episode_id: episode } as const : null);
                const phase = progress.get(task.task_id) ?? task.progress;
                const name = "project" in scope ? data?.title : scope.labels?.get(task.project_name);
                return (
                  <div key={task.task_id} data-task={task.task_id} className="flex items-center gap-3 rounded-xl p-2 hover:bg-(--sg-hover)">
                    <div className="min-w-0 flex-1">
                      <p className="truncate font-medium">{prompt || task.resource_id} · {t(`task_type_${task.task_type}`, { defaultValue: t("studio_generation") })}</p>
                      <p className="truncate text-xs text-muted-foreground">
                        {task.scope_kind === "global" ? t("mat_global") : name || task.project_name}{episode && ` · ${t("studio_episode_number", { episode })}`}{task.source === "agent" && " · Agent"}
                      </p>
                      {status === "running" && phase && <TextTaskPhaseLabel progress={phase}
                        fallback={t("tool_task_status_in_progress")} className="text-xs text-muted-foreground" />}
                      {status === "running" && <progress className="sg-progress mt-1 block h-1 w-full" aria-label={prompt || task.resource_id} />}
                      {status === "failed" && <p className="text-xs wrap-anywhere text-destructive">
                        {providerReasonOf(task) || task.error_message || task.error_detail || t("usage_status_failed")}
                      </p>}
                    </div>
                    <TaskElapsedReadout task={task} className="shrink-0 text-xs whitespace-nowrap text-muted-foreground" />
                    {status === "running" && <span className="max-w-32 text-xs text-muted-foreground">{t("studio_task_locked")}</span>}
                    {status === "queued" && <Button variant="ghost" size="xs" disabled={cancel.cancelling}
                      onClick={() => void cancel.requestSingle(task.task_id)}>{t("cancel_task")}</Button>}
                    {status === "failed" && task.scope_kind === "global" && task.error_code === "artifact_download_failed" && task.provider_job_id && task.provider_id &&
                      <Button size="xs" variant="outline" onClick={() => void useTasksStore.getState().retryDownload(task.task_id)
                        .catch((error: unknown) => useAppStore.getState().pushToast(errMsg(error), "error"))}>
                        {t("tool_name_retry_task_download")}
                      </Button>}
                    {(status === "succeeded" || status === "failed") && (target || !project) &&
                      <Button size="xs" variant="secondary" onClick={() => locate(task, target)}>
                        <LocateFixed aria-hidden />{t("view_location")}
                      </Button>}
                  </div>
                );
              })}
            </section>
          );
        })}
      </div>
      {cancel.request && <CancelConfirmDialog request={cancel.request} cancelling={cancel.cancelling}
        failed={cancel.failed} failureDetail={cancel.failureDetail} onConfirm={cancel.confirm} onDismiss={cancel.dismiss} />}
    </>
  );
}
