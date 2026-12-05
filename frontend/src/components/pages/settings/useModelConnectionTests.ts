import { useCallback, useEffect, useRef, useState } from "react";
import { API, ApiRequestError } from "@/api";
import type { ConnectivityErrorCode, ProviderModelItem, ProviderModelTestResult, TrialRunInfo } from "@/types";
import { errMsg } from "@/utils/async";

export const TEXT_BATCH_CONCURRENCY = 3;
export const MODEL_TEST_POLL_INTERVAL_MS = 2000;

export type ModelTestStatus =
  | "idle"
  | "queued"
  | "running"
  | "succeeded"
  | "failed"
  | "unsupported"
  | "busy"
  | "cancelled";

export interface ModelTestRowState {
  status: ModelTestStatus;
  latencyMs: number | null;
  errorCode: ConnectivityErrorCode | null;
  message: string | null;
  truncated?: boolean;
  responsePreview?: string | null;
  trialRunId?: string | null;
}

export interface ModelTestBatchProgress {
  completed: number;
  total: number;
}

export interface ModelConnectionTestsHandle {
  rowStates: Readonly<Record<string, ModelTestRowState>>;
  running: boolean;
  batchProgress: ModelTestBatchProgress | null;
  runModels: (models: readonly ProviderModelItem[], options?: { isBatch?: boolean }) => Promise<void>;
  stop: () => void;
  clearResults: () => void;
}

function abortableDelay(ms: number, signal: AbortSignal): Promise<boolean> {
  if (signal.aborted) return Promise.resolve(false);
  return new Promise((resolve) => {
    const onAbort = () => {
      clearTimeout(timer);
      resolve(false);
    };
    const timer = setTimeout(() => {
      signal.removeEventListener("abort", onAbort);
      resolve(true);
    }, ms);
    signal.addEventListener("abort", onAbort, { once: true });
  });
}

function rowStateFromModelProbe(result: ProviderModelTestResult): ModelTestRowState {
  if (result.success) {
    return {
      status: "succeeded",
      latencyMs: result.latency_ms,
      errorCode: null,
      message: result.message,
      truncated: result.truncated,
      responsePreview: result.response_preview,
    };
  }
  return {
    status: result.error_code === "unsupported" ? "unsupported" : "failed",
    latencyMs: result.latency_ms,
    errorCode: result.error_code,
    message: result.message,
    truncated: result.truncated,
    responsePreview: result.response_preview,
  };
}

function rowStateFromTrialRun(run: TrialRunInfo, startedAt: number): ModelTestRowState {
  const latencyMs =
    run.finished_at !== null && run.created_at > 0
      ? Math.max(1, Math.round((run.finished_at - run.created_at) * 1000))
      : Math.max(1, Date.now() - startedAt);
  if (run.status === "succeeded") {
    return {
      status: "succeeded",
      latencyMs,
      errorCode: null,
      message: null,
      trialRunId: run.id,
    };
  }
  const errorCode = run.diagnostic_error_code ?? null;
  return {
    status: errorCode === "unsupported" ? "unsupported" : "failed",
    latencyMs,
    errorCode,
    message: run.error,
    trialRunId: run.id,
  };
}

function isAbortError(err: unknown): boolean {
  return err instanceof DOMException && err.name === "AbortError";
}

export function needsBillingConfirmation(
  models: readonly ProviderModelItem[],
  options: { isBatch?: boolean } = {},
): boolean {
  if (options.isBatch || models.length > 1) return true;
  return models.some((m) => m.media_type !== "text");
}

export function useModelConnectionTests(
  providerId: string,
  options: { pollIntervalMs?: number } = {},
): ModelConnectionTestsHandle {
  const pollIntervalMs = options.pollIntervalMs ?? MODEL_TEST_POLL_INTERVAL_MS;
  const [trackedProviderId, setTrackedProviderId] = useState(providerId);
  const [rowStates, setRowStates] = useState<Record<string, ModelTestRowState>>({});
  const [running, setRunning] = useState(false);
  const [batchProgress, setBatchProgress] = useState<ModelTestBatchProgress | null>(null);

  if (trackedProviderId !== providerId) {
    setTrackedProviderId(providerId);
    setRowStates({});
    setRunning(false);
    setBatchProgress(null);
  }

  const sessionGenRef = useRef(0);
  const abortRef = useRef<AbortController | null>(null);
  const activeTrialRunIdRef = useRef<string | null>(null);
  const activeBatchIdsRef = useRef<readonly string[]>([]);

  const cancelActiveTrialRun = useCallback(() => {
    const runId = activeTrialRunIdRef.current;
    activeTrialRunIdRef.current = null;
    if (runId) {
      void API.cancelTrialRun(runId).catch(() => undefined);
    }
  }, []);

  const stop = useCallback(() => {
    sessionGenRef.current += 1;
    abortRef.current?.abort();
    abortRef.current = null;
    cancelActiveTrialRun();
    const batchIds = activeBatchIdsRef.current;
    activeBatchIdsRef.current = [];
    setRunning(false);
    setBatchProgress(null);
    if (batchIds.length > 0) {
      setRowStates((prev) => {
        const next = { ...prev };
        for (const id of batchIds) {
          const cur = next[id];
          if (cur && (cur.status === "queued" || cur.status === "running")) {
            next[id] = {
              status: "cancelled",
              latencyMs: null,
              errorCode: null,
              message: null,
            };
          }
        }
        return next;
      });
    }
  }, [cancelActiveTrialRun]);

  useEffect(() => {
    return () => {
      sessionGenRef.current += 1;
      abortRef.current?.abort();
      abortRef.current = null;
      cancelActiveTrialRun();
      activeBatchIdsRef.current = [];
    };
  }, [providerId, cancelActiveTrialRun]);

  const clearResults = useCallback(() => {
    setRowStates({});
  }, []);

  const runModels = useCallback(
    async (models: readonly ProviderModelItem[], runOptions: { isBatch?: boolean } = {}) => {
      const snapshot = [...models];
      if (snapshot.length === 0) return;

      const gen = sessionGenRef.current + 1;
      sessionGenRef.current = gen;
      abortRef.current?.abort();
      cancelActiveTrialRun();
      const controller = new AbortController();
      abortRef.current = controller;
      const signal = controller.signal;
      const isActive = () => sessionGenRef.current === gen && !signal.aborted;

      const isBatch = Boolean(runOptions.isBatch) || snapshot.length > 1;
      const ids = snapshot.map((m) => m.model_id);
      activeBatchIdsRef.current = ids;

      setRunning(true);
      setBatchProgress(isBatch ? { completed: 0, total: snapshot.length } : null);
      setRowStates((prev) => {
        const next = { ...prev };
        for (const model of snapshot) {
          next[model.model_id] = {
            status: "queued",
            latencyMs: null,
            errorCode: null,
            message: null,
          };
        }
        return next;
      });

      const updateRow = (modelId: string, state: ModelTestRowState) => {
        if (!isActive()) return;
        setRowStates((prev) => ({ ...prev, [modelId]: state }));
      };

      const markCompleted = () => {
        if (!isActive() || !isBatch) return;
        setBatchProgress((prev) => (prev ? { ...prev, completed: Math.min(prev.total, prev.completed + 1) } : prev));
      };

      const runTextOrAudioModel = async (model: ProviderModelItem) => {
        if (!isActive()) return;
        updateRow(model.model_id, {
          status: "running",
          latencyMs: null,
          errorCode: null,
          message: null,
        });
        const startedAt = Date.now();
        try {
          const result = await API.testProviderModel(providerId, model.model_id, { signal });
          if (!isActive()) return;
          updateRow(model.model_id, rowStateFromModelProbe(result));
        } catch (err) {
          if (!isActive() || isAbortError(err)) return;
          updateRow(model.model_id, {
            status: "failed",
            latencyMs: Math.max(1, Date.now() - startedAt),
            errorCode: "unknown",
            message: errMsg(err),
          });
        } finally {
          markCompleted();
        }
      };

      const runTrialMediaModel = async (model: ProviderModelItem) => {
        if (!isActive()) return;
        updateRow(model.model_id, {
          status: "running",
          latencyMs: null,
          errorCode: null,
          message: null,
        });
        const startedAt = Date.now();
        let trialRunId: string | null = null;
        try {
          let current = await API.createTrialRun(
            { model_ref: { provider_id: providerId, model_id: model.model_id } },
            {},
          );
          if (!isActive()) {
            void API.cancelTrialRun(current.id).catch(() => undefined);
            return;
          }
          trialRunId = current.id;
          activeTrialRunIdRef.current = current.id;

          while (current.status !== "succeeded" && current.status !== "failed") {
            const waited = await abortableDelay(pollIntervalMs, signal);
            if (!waited || !isActive()) return;
            current = await API.getTrialRun(current.id, { signal });
            if (!isActive()) return;
          }
          if (activeTrialRunIdRef.current === trialRunId) {
            activeTrialRunIdRef.current = null;
          }
          updateRow(model.model_id, rowStateFromTrialRun(current, startedAt));
        } catch (err) {
          if (trialRunId && activeTrialRunIdRef.current === trialRunId) {
            activeTrialRunIdRef.current = null;
          }
          if (!isActive() || isAbortError(err)) return;
          if (trialRunId) await API.cancelTrialRun(trialRunId).catch(() => undefined);
          if (!isActive()) return;
          const diagnostic = err instanceof ApiRequestError ? err.diagnostic : null;
          if (
            diagnostic &&
            typeof diagnostic === "object" &&
            "error_code" in diagnostic &&
            diagnostic.error_code === "unsupported"
          ) {
            updateRow(model.model_id, {
              status: "unsupported",
              latencyMs: Math.max(1, Date.now() - startedAt),
              errorCode: "unsupported",
              message: errMsg(err),
            });
          } else if (err instanceof ApiRequestError && err.status === 409) {
            updateRow(model.model_id, {
              status: "busy",
              latencyMs: null,
              errorCode: null,
              message: errMsg(err),
            });
          } else {
            updateRow(model.model_id, {
              status: "failed",
              latencyMs: Math.max(1, Date.now() - startedAt),
              errorCode: err instanceof ApiRequestError && err.status === 400 ? "invalid_config" : "unknown",
              message: errMsg(err),
            });
          }
        } finally {
          markCompleted();
        }
      };

      const textTargets = snapshot.filter((m) => m.media_type === "text");
      const mediaTargets = snapshot.filter((m) => m.media_type !== "text");

      const runTextLane = async () => {
        if (textTargets.length === 0) return;
        let nextIndex = 0;
        const workerCount = Math.min(TEXT_BATCH_CONCURRENCY, textTargets.length);
        const workers = Array.from({ length: workerCount }, async () => {
          while (isActive()) {
            const idx = nextIndex;
            nextIndex += 1;
            if (idx >= textTargets.length) return;
            await runTextOrAudioModel(textTargets[idx]);
          }
        });
        await Promise.all(workers);
      };

      const runMediaLane = async () => {
        for (const model of mediaTargets) {
          if (!isActive()) return;
          if (model.media_type === "audio") {
            await runTextOrAudioModel(model);
          } else {
            await runTrialMediaModel(model);
          }
        }
      };

      try {
        await Promise.all([runTextLane(), runMediaLane()]);
      } finally {
        if (abortRef.current === controller) {
          abortRef.current = null;
        }
        if (sessionGenRef.current === gen) {
          activeBatchIdsRef.current = [];
          setRunning(false);
          setBatchProgress(null);
        }
      }
    },
    [providerId, pollIntervalMs, cancelActiveTrialRun],
  );

  return { rowStates, running, batchProgress, runModels, stop, clearResults };
}
