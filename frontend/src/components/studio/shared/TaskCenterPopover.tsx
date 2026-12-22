import { ROUTE_APP_ASSETS } from "@/app-routes";
import { useAppStore } from "@/stores/app-store";
import { errMsg } from "@/utils/async";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { useLocation } from "wouter";
import { CircleCheck, CircleAlert, ListChecks, X } from "lucide-react";
import { cn } from "cn";
import { TaskElapsedReadout } from "@/components/shared/task-status/TaskElapsedReadout";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTitle, PopoverTrigger } from "@/components/ui/popover";
import { CancelConfirmDialog } from "@/components/studio/shared/CancelConfirmDialog";
import { useTaskCancellation } from "@/components/studio/shared/use-task-cancellation";
import { useProjectsStore } from "@/stores/projects-store";
import { useTasksStore } from "@/stores/tasks-store";
import type { FocusTarget, ProjectData, TaskItem } from "@/types";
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

function taskDestination(task: TaskItem, project: ProjectData | null): FocusTarget | null {
  if (task.scope_kind === "global") return null;
  const target = buildTaskTarget(task, project);
  if (target) return target;
  const episode = task.episode ?? episodeNumberFromTaskResource(task.resource_id) ?? episodeNumberFromScriptFile(task.script_file);
  if (!episode) return null;
  const timeline = task.payload.timeline_id;
  if (task.media_type === "render" && typeof timeline === "string" && timeline) {
    return { kind: "timeline", episode_id: episode, timeline_id: timeline };
  }
  return { kind: "episode", episode_id: episode };
}

function TaskGroups({ scope, close }: { scope: Scope; close: () => void }) {
  const { t } = useTranslation("dashboard");
  const [, navigate] = useLocation();
  const project = "project" in scope ? scope.project : null;
  const data = useProjectsStore((s) => project && s.currentProjectName === project ? s.currentProjectData : null);
  // The refresh owner combines listTasks with the complete active snapshot. A busy queue can outlive the recent page.
  const rows = useTasksStore((s) => s.rowsById);
  const recent = useTasksStore((s) => s.recentTaskIds);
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
                const rawPrompt = spec && typeof spec === "object" && "prompt" in spec ? spec.prompt : task.payload.prompt;
                const prompt = typeof rawPrompt === "string" ? rawPrompt : null;
                const target = taskDestination(task, data);
                const globalAsset = task.scope_kind === "global";
                const name = "project" in scope ? null : globalAsset ? t("mat_global") : scope.labels?.get(task.project_name) || task.project_name;
                const resource = globalAsset ? null : target?.kind === "episode" || target?.kind === "timeline"
                  ? t("studio_episode_number", { episode: target.episode_id })
                  : target?.kind === "shot" ? target.shot_id : task.resource_id;
                const type = t(`task_type_${task.task_type}`, { defaultValue: t("studio_generation") });
                const detail = status === "failed" ? providerReasonOf(task) || task.error_message || task.error_detail || t("usage_status_failed") : prompt;
                const clickable = !!target || globalAsset || !project;
                const Content = clickable ? "button" : "div";
                return (
                  <div key={task.task_id} data-task={task.task_id} className={cn("relative flex items-start gap-2 rounded-xl p-2", clickable && "hover:bg-(--sg-hover)")}>
                    <Content type={clickable ? "button" : undefined} className={cn("min-w-0 flex-1 text-left", clickable && "cursor-pointer outline-none after:absolute after:inset-0 after:rounded-xl focus-visible:after:ring-2 focus-visible:after:ring-ring")}
                      onClick={clickable ? () => locate(task, target) : undefined}>
                      <span className="flex h-6 items-center gap-1.5 font-medium">
                        {name && <span className="max-w-[45%] truncate rounded-md bg-muted px-1.5 text-xs font-semibold">{name}</span>}
                        <span className="truncate">{resource && `${resource} · `}{type}</span>
                      </span>
                      {detail && <span title={status === "failed" ? detail : undefined}
                        className={cn("text-xs", status === "failed" ? "line-clamp-2 wrap-anywhere text-destructive" : "block truncate text-muted-foreground")}>{detail}</span>}
                    </Content>
                    <TaskElapsedReadout task={task} className="shrink-0 text-xs leading-6 whitespace-nowrap text-muted-foreground tabular-nums" />
                    {status === "running" && <progress className="sg-progress my-2.5 h-1 w-10" aria-label={prompt || task.resource_id} />}
                    {status === "succeeded" && <CircleCheck aria-label={t(label)} className="my-1 size-4 text-muted-foreground" />}
                    {status === "failed" && <CircleAlert aria-label={t(label)} className="my-1 size-4 text-destructive" />}
                    {status === "queued" && <Button className="relative" variant="ghost" size="xs" disabled={cancel.cancelling}
                      onClick={() => void cancel.requestSingle(task.task_id)}>{t("cancel_task")}</Button>}
                    {status === "failed" && task.scope_kind === "global" && task.error_code === "artifact_download_failed" && task.provider_job_id && task.provider_id &&
                      <Button className="relative" size="xs" variant="outline" onClick={() => void useTasksStore.getState().retryDownload(task.task_id)
                        .catch((error: unknown) => useAppStore.getState().pushToast(errMsg(error), "error"))}>
                        {t("tool_name_retry_task_download")}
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
