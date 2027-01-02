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
  conflict: string | null;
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

type ArtifactRead =
  | { status: "checking" }
  | { status: "reading"; lookupError: string | null }
  | { status: "ready"; artifact: RenderArtifactView; lookupError: string | null }
  | { status: "failed"; error: string; lookupError: string | null };

type Watch = { id: string; task: TaskItem | null; conflict: string | null };

type RenderJob =
  | { phase: "idle"; result: TaskItem | null }
  | { phase: "requesting" }
  | { phase: "rejected"; error: string }
  | { phase: "watching"; watch: Watch }
  | { phase: "poll_failed"; watch: Watch; error: string };

interface RenderArtifactMachine {
  refresh?: number;
  read: ArtifactRead;
  job: RenderJob;
  finished: ReadonlySet<string>;
}

function watching(id: string, task: TaskItem | null = null, conflict: string | null = null): RenderJob {
  return { phase: "watching", watch: { id, task, conflict } };
}

function reconcileLookup(state: RenderArtifactMachine, latest?: TaskItem): RenderJob {
  const { job, finished } = state;
  if (job.phase !== "idle" && job.phase !== "rejected") return job;
  if (!latest || finished.has(latest.task_id)) return job;
  if (!isTerminalStatus(latest.status)) return watching(latest.task_id, latest);
  if (job.phase === "idle" && job.result && job.result.updated_at >= latest.updated_at) return job;
  return { phase: "idle", result: latest.status === "succeeded" ? null : latest };
}

function receiveTask(state: RenderArtifactMachine, task: TaskItem): RenderArtifactMachine {
  const { job, read } = state;
  if (job.phase !== "watching" || job.watch.id !== task.task_id) return state;
  if (!isTerminalStatus(task.status)) return { ...state, job: watching(task.task_id, task, job.watch.conflict) };
  return {
    ...state,
    finished: new Set(state.finished).add(task.task_id),
    job: { phase: "idle", result: task },
    read: read.status === "checking" ? read : { status: "reading", lookupError: read.lookupError },
  };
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
  const [machine, setMachine] = useState<RenderArtifactMachine>(() => ({
    refresh, read: { status: "checking" }, job: { phase: "idle", result: null }, finished: new Set(),
  }));
  const { read, job, finished } = machine;
  const scopeRef = useRef<AbortController | null>(null);

  const resourceId = kind === "final_cut" ? `${timelineId}.${narration}.${subtitles}`
    : kind === "jianying_draft" ? `${timelineId}.jianying_draft.${narration}` : `${timelineId}.${kind}`;
  const taskType = kind === "final_cut" || kind === "jianying_draft" ? `render_${kind}` : "render_storyboard_export";
  const matches = useCallback(
    (row: TaskItem) => row.project_name === projectName && row.task_type === taskType &&
      row.resource_id === resourceId && !finished.has(row.task_id),
    [projectName, taskType, resourceId, finished],
  );
  const active = useTasksStore((s) => selectActiveTasks(s).find(matches));
  if (machine.refresh !== refresh) {
    setMachine({
      ...machine, refresh, read: { status: "checking" },
      job: job.phase === "poll_failed" ? { phase: "watching", watch: job.watch } : job,
    });
  } else if (active && (job.phase === "idle" || job.phase === "rejected")) {
    setMachine({ ...machine, job: watching(active.task_id, active) });
  }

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
      setMachine((state) => ({
        ...state, read: { status: "reading", lookupError: null }, job: reconcileLookup(state, items[0]),
      }));
    }).catch((err: unknown) => {
      if (!signal.aborted) setMachine((state) => ({ ...state, read: { status: "reading", lookupError: errMsg(err) } }));
    });
    return () => controller.abort();
  }, [projectName, taskType, resourceId, refresh]);

  useEffect(() => {
    if (read.status !== "reading") return;
    const controller = new AbortController();
    const { signal } = controller;
    const complete = (next: ArtifactRead) => {
      if (!signal.aborted) setMachine((state) => state.read === read ? { ...state, read: next } : state);
    };
    void fetchArtifact(projectName, timelineId, kind, { narration, subtitles, revision }, signal)
      .then((artifact) => complete({ status: "ready", artifact, lookupError: read.lookupError }))
      .catch((err: unknown) => complete({ ...read, status: "failed", error: errMsg(err) }));
    return () => controller.abort();
  }, [projectName, timelineId, kind, narration, subtitles, revision, read]);

  const pollId = job.phase === "watching" ? job.watch.id : null;
  useEffect(() => {
    if (!pollId) return;
    const controller = new AbortController();
    const { signal } = controller;
    const poll = async () => {
      for (;;) {
        const task = await API.getTask(pollId);
        if (signal.aborted) return;
        setMachine((state) => receiveTask(state, task));
        if (isTerminalStatus(task.status)) return;
        await sleep(RENDER_TASK_POLL_MS, signal);
      }
    };
    void poll().catch((err: unknown) => {
      if (signal.aborted) return;
      setMachine((state) => state.job.phase === "watching" && state.job.watch.id === pollId
        ? { ...state, job: { phase: "poll_failed", watch: state.job.watch, error: errMsg(err) } }
        : state);
    });
    return () => controller.abort();
  }, [pollId, refresh]);

  const watch = job.phase === "watching" || job.phase === "poll_failed" ? job.watch : null;
  const requesting = job.phase === "requesting";
  const submitting = requesting || !!watch;
  const artifact = read.status === "ready" ? read.artifact : null;
  const loading = read.status === "checking" || read.status === "reading";
  const loadError = job.phase === "poll_failed" ? job.error : read.status === "checking" ? null
    : read.lookupError ?? (read.status === "failed" ? read.error : null);

  const submit = async (checkSelection?: () => Promise<boolean>) => {
    const signal = scopeRef.current?.signal;
    if (!signal || signal.aborted || loading || loadError || submitting) return;
    const transition = (next: RenderJob) => {
      if (!signal.aborted) setMachine((state) => ({ ...state, job: next }));
    };
    transition({ phase: "requesting" });
    try {
      if ((checkSelection && !await checkSelection()) || signal.aborted || selectActiveTasks(useTasksStore.getState()).some(matches)) {
        transition({ phase: "idle", result: null });
        return;
      }
      const result = await submitRender(projectName, timelineId, kind, { narration, subtitles, revision });
      transition(watching(result.task_id));
    } catch (err) {
      transition(err instanceof TaskSubmissionError && err.waitForTaskId
        ? watching(err.waitForTaskId, null, errMsg(err))
        : { phase: "rejected", error: errMsg(err) });
    }
  };

  const result = job.phase === "idle" ? job.result : null;
  const showResult = result && (!revision || result.payload.revision === revision) && read.status !== "checking"
    && (result.status !== "succeeded" || (artifact?.status === "current" && !loadError));
  return {
    artifact, loading, loadError, task: watch?.task ?? (showResult ? result : null),
    submitting, requesting, submitError: job.phase === "rejected" ? job.error : null,
    conflict: watch?.conflict ?? null, submit,
  };
}
