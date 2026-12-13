import { useCallback, useEffect, useRef, useState } from "react";
import { API } from "@/api";
import { TaskSubmissionError } from "@/actions/single-task";
import { submitRender } from "@/actions/render";
import { errMsg, reportNonAbortError } from "@/utils/async";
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
  submit: () => Promise<void>;
}

function fetchArtifact(
  projectName: string,
  timelineId: string,
  kind: RenderKind,
  options: RenderOptions,
  signal: AbortSignal,
): Promise<RenderArtifactView> {
  return kind === "final_cut"
    ? API.getFinalCutStatus(projectName, timelineId, { ...options, signal })
    : kind === "jianying_draft"
      ? API.getJianyingDraftStatus(projectName, timelineId, { narration: options.narration, signal })
      : API.getStoryboardExportStatus(projectName, timelineId, kind, signal);
}

async function latestRenderTask(
  projectName: string, kind: RenderKind, artifact: RenderArtifactView, signal: AbortSignal,
) {
  const id = artifact.timeline_id;
  const resourceId = "subtitles" in artifact ? `${id}.${artifact.narration}.${artifact.subtitles}`
    : "narration" in artifact ? `${id}.jianying_draft.${artifact.narration}` : `${id}.${kind}`;
  const taskType = "missing" in artifact ? "render_storyboard_export" : `render_${kind}`;
  try {
    const page = await API.listTasks({ projectName, taskType, resourceId, pageSize: 1 }, { signal });
    return page.items[0];
  } catch (err) {
    reportNonAbortError("render-artifact:list-tasks", err, signal);
  }
}

function sleep(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(resolve, ms);
    signal.addEventListener(
      "abort",
      () => {
        clearTimeout(timer);
        reject(signal.reason instanceof Error ? signal.reason : new DOMException("Aborted", "AbortError"));
      },
      { once: true },
    );
  });
}

export function useRenderArtifact(
  projectName: string,
  timelineId: string,
  kind: RenderKind,
  narration: TimelineNarration,
  subtitles: SubtitleMode,
  revision?: number,
): RenderArtifactState {
  const [artifact, setArtifact] = useState<RenderArtifactView | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [task, setTask] = useState<TaskItem | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [requesting, setRequesting] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const scopeRef = useRef<AbortController | null>(null);

  const load = useCallback(
    async (signal: AbortSignal): Promise<RenderArtifactView | null> => {
      setLoading(true);
      setLoadError(null);
      try {
        const next = await fetchArtifact(projectName, timelineId, kind, { narration, subtitles }, signal);
        if (signal.aborted) return null;
        setArtifact(next);
        return next;
      } catch (err) {
        if (signal.aborted) return null;
        setLoadError(errMsg(err));
        return null;
      } finally {
        // react-doctor-disable-next-line react-doctor/no-loading-flag-reset-outside-finally -- 已在 finally 中复位；被 abort 时由接管的新一轮加载负责复位
        if (!signal.aborted) setLoading(false);
      }
    },
    [projectName, timelineId, kind, narration, subtitles],
  );

  const poll = useCallback(
    async (taskId: string, signal: AbortSignal) => {
      for (;;) {
        const current = await API.getTask(taskId);
        if (signal.aborted) return;
        setTask(current);
        if (isTerminalStatus(current.status)) {
          if (current.status === "succeeded") await load(signal);
          return;
        }
        await sleep(RENDER_TASK_POLL_MS, signal);
      }
    },
    [load],
  );

  const follow = useCallback(
    async (start: () => Promise<string>, signal: AbortSignal) => {
      setSubmitting(true);
      setSubmitError(null);
      setTask(null);
      try {
        const taskId = await start();
        if (signal.aborted) return;
        await poll(taskId, signal);
      } catch (err) {
        if (signal.aborted) return;
        setSubmitError(errMsg(err));
      } finally {
        // react-doctor-disable-next-line react-doctor/no-loading-flag-reset-outside-finally -- 已在 finally 中复位；被 abort 时取消域已作废，由接管方负责复位
        if (!signal.aborted) setSubmitting(false);
      }
    },
    [poll],
  );

  useEffect(() => {
    const controller = new AbortController();
    scopeRef.current = controller;
    void (async () => {
      const loaded = await load(controller.signal);
      if (loaded === null || controller.signal.aborted) return;
      const active = await latestRenderTask(projectName, kind, loaded, controller.signal);
      if (!active || controller.signal.aborted || (revision && revision !== active.payload.revision)) return;
      if (isTerminalStatus(active.status)) {
        if (active.status !== "succeeded") setTask(active);
        return;
      }
      await follow(() => Promise.resolve(active.task_id), controller.signal);
    })();
    return () => controller.abort();
  }, [load, follow, projectName, kind, revision]);

  const submit = useCallback(async () => {
    const signal = scopeRef.current?.signal;
    if (!signal || signal.aborted) return;
    await follow(async () => {
      setRequesting(true);
      try {
        return (await submitRender(projectName, timelineId, kind, { narration, subtitles, revision })).task_id;
      } catch (err) {
        if (signal.aborted || !(err instanceof TaskSubmissionError) || !err.waitForTaskId) throw err;
        setSubmitError(err.message);
        return err.waitForTaskId;
      } finally {
        if (!signal.aborted) setRequesting(false);
      }
    }, signal);
  }, [projectName, timelineId, kind, narration, subtitles, revision, follow]);

  return { artifact, loading, loadError, task, submitting, requesting, submitError, submit };
}
