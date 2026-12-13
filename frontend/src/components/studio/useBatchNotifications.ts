import { useCallback, useEffect, useLayoutEffect, useRef } from "react";
import { useTranslation } from "react-i18next";
import { API } from "@/api";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import { useTasksStore } from "@/stores/tasks-store";
import { isTerminalStatus, type BatchProgress, type FocusTarget, type ProjectData } from "@/types";
import { buildTaskTarget, episodeNumberFromTaskResource } from "@/utils/tasks/task-target";
import type { useStudioChanges } from "./useStudioChanges";

function memberTarget(member: BatchProgress["members"][number], project: ProjectData): FocusTarget | null {
  if (member.target_deleted) return null;
  const { task, unit_id, failed_units } = member;
  const episode = episodeNumberFromTaskResource(task.resource_id);
  if (episode && task.task_type.startsWith("text_")) {
    return failed_units.length ? { kind: "shot", episode_id: episode, shot_id: failed_units[0] }
      : { kind: "episode", episode_id: episode };
  }
  return buildTaskTarget(task, project, task.task_type === "grid" ? unit_id : undefined);
}

/** 终态事件负责及时唤醒，任务快照补上断线期间的变化。整个工作台会话按提交批次去重。 */
export function useBatchNotifications(
  project: string | null,
  open: (target: FocusTarget) => void,
  mark: ReturnType<typeof useStudioChanges>,
) {
  const { t } = useTranslation("dashboard");
  const latest = useRef({ open, t });
  useLayoutEffect(() => { latest.current = { open, t }; }, [open, t]);
  const enqueue = useRef<(ids: string[]) => void>(null);

  useEffect(() => {
    if (!project) return;
    const projectName = project;
    const controller = new AbortController();
    const { signal } = controller;
    const announced = new Set<string>();
    // 同一任务可能同时出现在 SSE 和刷新快照中。读取失败或仍在提交时保留待查项。
    const observed = new Set<string>();
    const pending = new Set<string>();
    let running = false;

    function announce(batch: BatchProgress, data: ProjectData) {
      if (announced.has(batch.batch_id) || !batch.done || !batch.members.length) return;
      announced.add(batch.batch_id);
      const { counts, members } = batch;
      const { t } = latest.current;
      const member = members.find((m) => m.status === "failed") ?? members.find((m) => m.status === "cancelled")
        ?? members.find((m) => !m.target_deleted) ?? members[0];
      const target = memberTarget(member, data);
      const kind = member.task.task_type;
      const type = members.every((m) => m.task.task_type === kind)
        ? t(`task_type_${kind}`, { defaultValue: t("studio_generation") }) : t("studio_generation");
      const episode = target && "episode_id" in target ? t("studio_episode_number", { episode: target.episode_id }) : "";
      const primary = target?.kind === "shot" ? target.shot_id : target?.kind === "asset" ? target.asset_id : "";
      const ids = members.map((m) => m.task.task_type === "grid" ? m.unit_id : m.task.resource_id);
      const scope = ids.length > 1 ? ids.slice(0, 4).join(t("shots_id_separator")) + (ids.length > 4 ? "…" : "") : primary;
      const partial = member.failed_units.length > 0;
      const deleted = members.some((m) => m.target_deleted);
      const issues = counts.failed + counts.cancelled + counts.blocked;
      const summary = partial ? t("prompt_authoring_partial_notification", {
        episode, writtenCount: member.written_count, failedCount: member.failed_units.length,
      }) : !issues && kind === "grid" ? t("studio_grid_complete")
        : issues || counts.total > 1 ? t("studio_batch_counts", { ...counts, ok: counts.succeeded })
        : t("studio_task_complete");
      const text = [episode, issues ? primary : scope, type, summary, deleted && t("task_target_deleted")].filter(Boolean).join(" · ");
      useAppStore.getState().pushNotification(text, issues || deleted || partial ? "warning" : "success", {
        target,
        // 全集网格的工具栏就在浮层下方。保留铃铛入口，不遮住多选和筛选。
        silent: !!document.getElementById("shot-grid-title"),
        action: target ? { label: t("view_location"), onClick: () => { if (!signal.aborted) latest.current.open(target); } } : undefined,
      });
    }

    async function flush() {
      const state = useProjectsStore.getState();
      const data = state.currentProjectData;
      if (running || signal.aborted || document.hidden || !data || state.currentProjectName !== project || !pending.size) return;
      running = true;
      const ids = [...pending].slice(0, 200);
      ids.forEach((id) => pending.delete(id));
      let batches: BatchProgress[];
      try {
        batches = await API.batchesForTasks(projectName, ids, signal);
      } catch {
        // 与现有任务轮询共用重试时机。
        ids.forEach((id) => pending.add(id));
        return;
      } finally {
        running = false;
      }
      if (signal.aborted) return;
      if (document.hidden) {
        ids.forEach((id) => pending.add(id));
        return;
      }
      const grids: FocusTarget[] = [];
      for (const batch of batches) {
        for (const m of batch.members) {
          if (m.task.task_type !== "grid" || m.status !== "succeeded" || !ids.includes(m.task.task_id)) continue;
          const target = memberTarget(m, data);
          if (target) grids.push(target);
        }
        announce(batch, data);
      }
      if (grids.length) mark(grids.map((target) => ({ target, entity_type: "grid", action: "grid_ready" })));
      if (pending.size) void flush();
      // 内嵌 Agent 可能在最后一项执行结束之后才正式封批。
      for (const batch of batches) {
        if (batch.submission_state !== "submitting") continue;
        const member = batch.members.find((m) => ids.includes(m.task.task_id));
        if (member) pending.add(member.task.task_id);
      }
    }

    const observe = (id: string) => {
      if (observed.has(id)) return;
      observed.add(id);
      pending.add(id);
    };
    enqueue.current = (ids) => {
      ids.forEach(observe);
      void flush();
    };
    let seeded = false;
    const unsubscribe = useTasksStore.subscribe((next, prev) => {
      if (!next.connected || next.recentTaskIds === prev.recentTaskIds || next.refreshScope?.projectName !== project) return;
      if (seeded) {
        for (const id of prev.activeTaskIds) if (!next.activeTaskIds.has(id)) observe(id);
        for (const id of next.recentTaskIds) {
          const task = next.rowsById.get(id);
          if (task?.batch_id && isTerminalStatus(task.status) && prev.rowsById.get(id)?.status !== task.status) observe(id);
        }
      }
      seeded = true;
      void flush();
    });
    const ready = useProjectsStore.subscribe((next, prev) => {
      if (!prev.currentProjectData && next.currentProjectData) void flush();
    });
    const resume = () => void flush();
    document.addEventListener("visibilitychange", resume);
    return () => {
      controller.abort();
      unsubscribe();
      ready();
      document.removeEventListener("visibilitychange", resume);
    };
  }, [project, mark]);

  return useCallback((ids: string[]) => enqueue.current?.(ids), []);
}
