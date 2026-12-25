import { useCallback, useEffect, useLayoutEffect, useRef } from "react";
import { useTranslation } from "react-i18next";
import { API } from "@/api";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import { onTaskSnapshot, useTasksStore } from "@/stores/tasks-store";
import { isTerminalStatus, type BatchProgress, type FocusTarget, type ProjectChange, type ProjectData } from "@/types";
import { clientWindowId } from "@/utils/projects/change-source";
import { buildTaskTarget, episodeNumberFromTaskResource } from "@/utils/tasks/task-target";
import type { NotificationTarget } from "./useOpenNotification";
import type { useStudioChanges } from "./useStudioChanges";

function memberTarget(member: BatchProgress["members"][number], project: ProjectData): NotificationTarget | null {
  if (member.target_deleted) return null;
  const { task, unit_id, failed_units } = member;
  if (task.target) return task.target;
  const episode = episodeNumberFromTaskResource(task.resource_id);
  if (episode && task.task_type.startsWith("text_")) {
    return failed_units.length ? { kind: "shot", episode_id: episode, shot_id: failed_units[0] }
      : { kind: "episode", episode_id: episode };
  }
  const target = buildTaskTarget(task, project, task.task_type === "grid" ? unit_id : undefined);
  // HTTP 重画只返回整张联合图，查看时打开所属集的分镜阶段。
  return target?.kind === "episode" && task.task_type === "grid" ? { ...target, stage: "shots" } : target;
}

/** 终态事件负责及时唤醒，任务快照补上断线期间的变化。完成通知按批次去重，高亮按任务和目标去重。 */
export function useBatchNotifications(
  project: string | null,
  open: (target: FocusTarget) => void,
  mark: ReturnType<typeof useStudioChanges>,
) {
  const { t } = useTranslation("dashboard");
  const latest = useRef({ open, t });
  useLayoutEffect(() => { latest.current = { open, t }; }, [open, t]);
  const enqueue = useRef<(ids: string[], gridReady?: ProjectChange[]) => void>(null);

  useEffect(() => {
    if (!project) return;
    const projectName = project;
    const controller = new AbortController();
    const { signal } = controller;
    const announced = new Set<string>();
    const markedGridTargets = new Set<string>();
    // 同一任务可能同时出现在 SSE 和刷新快照中。读取失败或仍在提交时保留待查项。
    const observed = new Map<string, "handled" | "unmatched">();
    // 终态或快照可能早于刷新后的 grid_ready，读批次期间仍可补入原始事件。
    const pending = new Map<string, { changes?: ProjectChange[] }>();
    // grid_ready 预读时，另一批可能还没关联到任务。首次终态须重新读取成员。
    const previewed = new Set<string>();
    const retry = new Set<string>();
    let running = false;

    function announce(batch: BatchProgress, data: ProjectData) {
      if (announced.has(batch.batch_id) || !batch.done || !batch.members.length) return;
      announced.add(batch.batch_id);
      const { counts, members } = batch;
      const { t } = latest.current;
      const available = members.filter((m) => !m.target_deleted);
      const member = available.find((m) => m.status === "failed") ?? available.find((m) => m.status === "cancelled")
        ?? available[0] ?? members[0];
      const target = memberTarget(member, data);
      const kind = member.task.task_type;
      const type = members.every((m) => m.task.task_type === kind)
        ? t(`task_type_${kind}`, { defaultValue: t("studio_generation") }) : t("studio_generation");
      const episode = target && "episode_id" in target ? t("studio_episode_number", { episode: target.episode_id }) : "";
      const primary = target?.kind === "shot" ? target.shot_id : target?.kind === "asset" ? target.asset_id : "";
      const ids = members.flatMap((m) => m.task.task_type !== "grid" ? [m.task.resource_id]
        : m.unit_id === m.task.resource_id ? [] : [m.unit_id]);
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

    // 没有可见批次（如旧版直接入队）时，只提示已收到的项目变更，兼容终态先到。
    function markUnmatched(id: string, changes?: ProjectChange[]) {
      if (!changes?.length || observed.get(id) !== "unmatched") return;
      observed.set(id, "handled");
      mark(changes);
    }

    async function flush() {
      if (running || signal.aborted || document.hidden || !pending.size) return;
      const state = useProjectsStore.getState();
      if (!state.currentProjectData || state.currentProjectName !== projectName) return;
      running = true;
      const queried = new Map([...pending].slice(0, 200));
      let batches: BatchProgress[];
      try {
        batches = await API.batchesForTasks(projectName, [...queried.keys()], signal);
      } catch {
        // 与现有任务轮询共用重试时机。
        return;
      } finally {
        running = false;
      }
      if (signal.aborted) return;
      const current = useProjectsStore.getState();
      if (document.hidden || current.currentProjectName !== projectName || !current.currentProjectData) {
        return;
      }
      for (const id of queried.keys()) retry.delete(id);
      const grids: FocusTarget[] = [];
      for (const batch of batches) {
        for (const m of batch.members) {
          if (!queried.has(m.task.task_id)) continue;
          observed.set(m.task.task_id, "handled");
          // Worker 先广播联合图就绪再落任务终态，复用它的批次也可能尚未封批。
          if (!isTerminalStatus(m.status) || batch.submission_state === "submitting") {
            retry.add(m.task.task_id);
            continue;
          }
          if (m.task.task_type !== "grid" || m.status !== "succeeded") continue;
          if (m.task.origin_window_id === clientWindowId) continue;
          const target = memberTarget(m, current.currentProjectData);
          if (!target) continue;
          // 同一任务可被多个批次复用，整图和按镜提交指向的目标可能不同。
          const key = JSON.stringify([m.task.task_id, target]);
          if (markedGridTargets.has(key)) continue;
          markedGridTargets.add(key);
          grids.push(target);
        }
        announce(batch, current.currentProjectData);
      }
      for (const [id, entry] of queried) {
        // 查询开始后收到的终态或新回执可能带来另一批，留给下一次查询。
        if (pending.get(id) !== entry) continue;
        if (!observed.has(id)) observed.set(id, "unmatched");
        markUnmatched(id, entry.changes);
        pending.delete(id);
      }
      if (grids.length) mark(grids.map((target) => ({ target, entity_type: "grid", action: "grid_ready" })));
      if (pending.size) void flush();
    }

    const recheck = (id: string) => {
      previewed.delete(id);
      pending.set(id, { changes: pending.get(id)?.changes });
    };
    const observe = (id: string) => {
      if (!pending.has(id) && (!observed.has(id) || retry.has(id))) pending.set(id, {});
    };
    enqueue.current = (ids, gridReady) => {
      for (const id of ids) {
        if (gridReady && !pending.has(id) && !observed.has(id)) previewed.add(id);
        if (!gridReady && previewed.has(id)) recheck(id);
        else observe(id);
        const entry = pending.get(id);
        if (gridReady && entry) entry.changes = gridReady;
        else markUnmatched(id, gridReady);
      }
      void flush();
    };
    const historical = new Set<string>();
    for (const row of useTasksStore.getState().rowsById.values()) {
      if (row.project_name === projectName && isTerminalStatus(row.status)) historical.add(row.task_id);
    }
    let hasSnapshot = false;
    const unsubscribe = useTasksStore.subscribe((next, prev) => {
      if (next.refreshScope?.projectName !== projectName || next.refreshScope !== prev.refreshScope) return;
      const before = pending.size;
      if (next.terminalSubmissions !== prev.terminalSubmissions) next.terminalSubmissions.forEach(recheck);
      // 复用回执仍为运行中时，任务退出活动表才确认结束，此时早先的批次查询可能已过期。
      if (next.activeTaskIds !== prev.activeTaskIds) {
        for (const id of prev.activeTaskIds) {
          if (!next.activeTaskIds.has(id) && prev.rowsById.get(id)?.project_name === projectName) recheck(id);
        }
      }
      const snapshot = next.connected && (
        next.recentTaskIds !== prev.recentTaskIds ||
        next.rowsById !== prev.rowsById ||
        !prev.connected ||
        retry.size > 0 ||
        pending.size > 0
      );
      if (snapshot) {
        retry.forEach(observe);
        // 首次读取只比较已有行；后续最近页还可补上两次轮询间开始并结束的短任务。
        for (const id of next.recentTaskIds) {
          const task = next.rowsById.get(id);
          if (!task || task.project_name !== projectName || !isTerminalStatus(task.status)) continue;
          const previous = prev.rowsById.get(id);
          if (previewed.has(id)) recheck(id);
          else if (previous && !isTerminalStatus(previous.status)) observe(id);
          else if (!hasSnapshot) historical.add(id);
          else if (!previous && task.batch_id && !historical.has(id)) observe(id);
        }
        hasSnapshot = true;
      }
      if (snapshot || pending.size > before) void flush();
    });
    const unsubSnapshot = onTaskSnapshot(() => {
      const state = useTasksStore.getState();
      if (!state.connected || state.refreshScope?.projectName !== projectName) return;
      if (!retry.size && !pending.size) return;
      retry.forEach(observe);
      void flush();
    });
    const ready = useProjectsStore.subscribe((next, prev) => {
      if (next.currentProjectName === projectName && next.currentProjectData &&
          (prev.currentProjectName !== projectName || !prev.currentProjectData)) void flush();
    });
    const resume = () => void flush();
    document.addEventListener("visibilitychange", resume);
    return () => {
      enqueue.current = null;
      controller.abort();
      unsubscribe();
      unsubSnapshot();
      ready();
      document.removeEventListener("visibilitychange", resume);
    };
  }, [project, mark]);

  return useCallback((ids: string[], gridReady?: ProjectChange[]) => enqueue.current?.(ids, gridReady), []);
}
