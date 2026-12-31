import { useCallback, useEffect, useRef, useState } from "react";
import { API } from "@/api";
import i18n from "@/i18n";
import { TaskSubmissionError } from "@/actions/single-task";
import { submitRender } from "@/actions/render";
import { selectActiveTasks, useTasksStore } from "@/stores/tasks-store";
import { errMsg } from "@/utils/async";
import { isTerminalStatus } from "@/types";
import type { FinalCutStatus, JianyingDraftStatus, RenderKind, RenderOptions, StoryboardExportStatus, SubtitleMode, TaskItem } from "@/types";
import type { TimelineNarration } from "@/types/edit-timeline";

export const RENDER_TASK_POLL_MS = 2000;

export type RenderArtifactView = FinalCutStatus | JianyingDraftStatus | StoryboardExportStatus;

export interface RenderArtifactState {
  artifact: RenderArtifactView | null;
  loading: boolean;
  loadError: string | null;
  task: TaskItem | null;
  submitting: boolean;
  requesting: boolean;
  submitError: string | null;
  submit: (checkSelection?: () => Promise<boolean>) => Promise<void>;
}

async function fetchArtifact(
  projectName: string,
  timelineId: string,
  kind: RenderKind,
  options: RenderOptions,
  signal: AbortSignal,
): Promise<RenderArtifactView> {
  if (kind !== "final_cut" && kind !== "jianying_draft") {
    const next = await API.getStoryboardExportStatus(projectName, timelineId, kind, options.revision!, signal);
    return next.revision !== options.revision && next.status === "current" ? { ...next, status: "stale" } : next;
  }
  const next = kind === "final_cut"
    ? await API.getFinalCutStatus(projectName, timelineId, { ...options, signal })
    : await API.getJianyingDraftStatus(projectName, timelineId, { narration: options.narration, signal });
  // 旧接口只对最新剪法判定时效。显示“最新”前核对弹窗仍是该修订。
  if (options.revision && next.status === "current") {
    const latest = await API.getEditTimeline(projectName, timelineId, { signal });
    if (latest.latest_revision !== options.revision) throw new Error(i18n.t("dashboard:export_changed"));
  }
  return next;
}

function sleep(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    const abort = () => {
      clearTimeout(timer);
      reject(signal.reason instanceof Error ? signal.reason : new DOMException("Aborted", "AbortError"));
    };
    const timer = setTimeout(() => {
      signal.removeEventListener("abort", abort);
      resolve();
    }, ms);
    signal.addEventListener("abort", abort, { once: true });
  });
}

export function useRenderArtifact(
  projectName: string,
  timelineId: string,
  kind: RenderKind,
  narration: TimelineNarration,
  subtitles: SubtitleMode,
  revision?: number,
  refresh?: number,
): RenderArtifactState {
  const [lookup, setLookup] = useState<{ refresh?: number; error?: string; latest?: TaskItem }>();
  const [read, setRead] = useState<{ key: string; artifact?: RenderArtifactView; error?: string }>();
  const [task, setTask] = useState<TaskItem | null>(null);
  const [requesting, setRequesting] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [watchId, setWatchId] = useState<string>();
  // 轮询终态比 store 的下一次活跃任务快照更早到达时，不能重新接回已经结束的任务。
  const [finished, setFinished] = useState<ReadonlySet<string>>(() => new Set());
  const [pollError, setPollError] = useState<{ id: string; refresh?: number; message: string }>();
  const scopeRef = useRef<AbortController | null>(null);

  // 队列按产物占用，不按修订占用。渲染任务不在普通素材的 ResourceKind 列表中。
  const resourceId = kind === "final_cut" ? `${timelineId}.${narration}.${subtitles}`
    : kind === "jianying_draft" ? `${timelineId}.jianying_draft.${narration}` : `${timelineId}.${kind}`;
  const taskType = kind === "final_cut" || kind === "jianying_draft" ? `render_${kind}` : "render_storyboard_export";
  const matches = useCallback(
    (row: TaskItem) => row.project_name === projectName && row.task_type === taskType &&
      row.resource_id === resourceId && !finished.has(row.task_id),
    [projectName, taskType, resourceId, finished],
  );
  const active = useTasksStore((s) => selectActiveTasks(s).find(matches));
  const checking = !lookup || lookup.refresh !== refresh;
  const latest = lookup?.latest;
  const queuedId = latest && !isTerminalStatus(latest.status) ? latest.task_id : undefined;
  const taskId = [watchId, active?.task_id, queuedId].find((id) => id && !finished.has(id));
  const terminal = task && isTerminalStatus(task.status) ? task : null;
  // 刷新、任务切换或结束时，旧文件与错误立即退出当前操作，直到新一轮查询完成。
  const key = JSON.stringify([refresh, taskId, terminal?.task_id]);
  const artifact = read?.key === key ? read.artifact ?? null : null;
  const loading = checking || read?.key !== key;
  const pollingFailed = pollError && pollError.id === taskId && pollError.refresh === refresh;
  const loadError = (pollingFailed ? pollError.message : null) ?? lookup?.error ?? (loading ? null : read?.error) ?? null;

  useEffect(() => {
    const controller = new AbortController();
    scopeRef.current = controller;
    return () => controller.abort();
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    void API.listTasks({ projectName, taskType, resourceId, pageSize: 1 }, { signal }).then(({ items }) => {
      if (signal.aborted) return;
      const row = items[0];
      setLookup({ refresh, latest: row });
      // 即使下一轮列表暂时为空，也要等本次接回的任务返回终态。
      if (row && !isTerminalStatus(row.status)) {
        setWatchId((id) => id ?? row.task_id);
        setTask((current) => current ?? row);
      }
    }).catch((err: unknown) => {
      if (!signal.aborted) setLookup({ refresh, error: errMsg(err) });
    });
    return () => controller.abort();
  }, [projectName, taskType, resourceId, refresh]);

  useEffect(() => {
    if (checking) return;
    const controller = new AbortController();
    const { signal } = controller;
    void fetchArtifact(projectName, timelineId, kind, { narration, subtitles, revision }, signal)
      .then((next) => { if (!signal.aborted) setRead({ key, artifact: next }); })
      .catch((err: unknown) => { if (!signal.aborted) setRead({ key, error: errMsg(err) }); });
    return () => controller.abort();
  }, [projectName, timelineId, kind, narration, subtitles, revision, checking, key]);

  useEffect(() => {
    if (!taskId || requesting || pollingFailed) return;
    const controller = new AbortController();
    const { signal } = controller;
    const poll = async () => {
      for (;;) {
        const current = await API.getTask(taskId);
        if (signal.aborted) return;
        setTask(current);
        if (isTerminalStatus(current.status)) {
          setFinished((ids) => new Set(ids).add(taskId));
          setWatchId(undefined);
          return;
        }
        setWatchId(taskId);
        await sleep(RENDER_TASK_POLL_MS, signal);
      }
    };
    void poll().catch((err: unknown) => {
      if (!signal.aborted) setPollError({ id: taskId, refresh, message: errMsg(err) });
    });
    return () => controller.abort();
  }, [taskId, refresh, requesting, pollingFailed]);

  const submit = async (checkSelection?: () => Promise<boolean>) => {
    const signal = scopeRef.current?.signal;
    if (!signal || signal.aborted || loading || loadError || taskId || requesting) return;
    setRequesting(true);
    setSubmitError(null);
    try {
      if (checkSelection && !await checkSelection()) return;
      if (signal.aborted || selectActiveTasks(useTasksStore.getState()).some(matches)) return;
      const result = await submitRender(projectName, timelineId, kind, { narration, subtitles, revision });
      if (!signal.aborted) setWatchId(result.task_id);
    } catch (err) {
      if (signal.aborted) return;
      setSubmitError(errMsg(err));
      if (err instanceof TaskSubmissionError && err.waitForTaskId) setWatchId(err.waitForTaskId);
    } finally {
      if (!signal.aborted) setRequesting(false);
    }
  };

  const running = [task, active, latest].find((row) => row && row.task_id === taskId);
  const result = latest && terminal && latest.updated_at > terminal.updated_at ? latest : terminal ?? latest;
  const showResult = result && isTerminalStatus(result.status) && (!revision || result.payload.revision === revision)
    && !checking && (result.status !== "succeeded" || (result === terminal && artifact?.status === "current" && !loadError));
  return {
    artifact, loading, loadError, task: taskId ? running ?? null : !requesting && showResult ? result : null,
    submitting: requesting || !!taskId, requesting, submitError, submit,
  };
}
