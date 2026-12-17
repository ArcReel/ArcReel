import { useCallback, useLayoutEffect, useRef, useState } from "react";
import { API, ApiRequestError } from "@/api";
import type { ConnectivityErrorCode, ProviderModelItem, ProviderModelTestResult, TrialRunInfo } from "@/types";
import { errMsg, isAbortError, reportNonAbortError } from "@/utils/async";

export const MODEL_TEST_BATCH_CONCURRENCY = 3;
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
  invalidateModel: (modelId: string) => void;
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

async function runBounded<T>(
  items: readonly T[],
  concurrency: number,
  isActive: () => boolean,
  worker: (item: T) => Promise<void>,
): Promise<void> {
  if (items.length === 0) return;
  let nextIndex = 0;
  const workers = Array.from({ length: Math.min(concurrency, items.length) }, async () => {
    while (isActive()) {
      const idx = nextIndex;
      nextIndex += 1;
      if (idx >= items.length) return;
      await worker(items[idx]);
    }
  });
  await Promise.all(workers);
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

export function needsBillingConfirmation(
  models: readonly ProviderModelItem[],
): boolean {
  return models.length > 0;
}

export function useModelConnectionTests(
  providerId: string,
  options: { pollIntervalMs?: number; connectionVersion?: number } = {},
): ModelConnectionTestsHandle {
  const pollIntervalMs = options.pollIntervalMs ?? MODEL_TEST_POLL_INTERVAL_MS;
  const { connectionVersion } = options;
  const [connection, setConnection] = useState({ providerId, connectionVersion });
  const [rowStates, setRowStates] = useState<Record<string, ModelTestRowState>>({});
  const [running, setRunning] = useState(false);
  const [batchProgress, setBatchProgress] = useState<ModelTestBatchProgress | null>(null);

  if (connection.providerId !== providerId || connection.connectionVersion !== connectionVersion) {
    setConnection({ providerId, connectionVersion });
    setRowStates({});
    setRunning(false);
    setBatchProgress(null);
  }

  const sessionGenRef = useRef(0);
  const stoppedGenRef = useRef<number | null>(null);
  const modelGenRef = useRef<Record<string, number>>({});
  const mountedProviderRef = useRef<string | null>(providerId);
  const abortRef = useRef<AbortController | null>(null);
  const activeTrialRunsRef = useRef<Map<string, { modelId: string; modelGen: number }>>(new Map());
  const activeBatchIdsRef = useRef<readonly string[]>([]);

  const reportCancelFailure = useCallback(
    (runId: string, modelId: string, modelGen: number, expectedStopGen: number, err: unknown) => {
      if (err instanceof ApiRequestError && err.status === 404) return;
      if (
        stoppedGenRef.current !== expectedStopGen ||
        sessionGenRef.current !== expectedStopGen ||
        mountedProviderRef.current !== providerId ||
        (modelGenRef.current[modelId] ?? 0) !== modelGen
      ) {
        return;
      }
      setRowStates((prev) => ({
        ...prev,
        [modelId]: {
          status: "failed",
          latencyMs: null,
          errorCode: "network_error",
          message: errMsg(err),
          trialRunId: runId,
        },
      }));
    },
    [providerId],
  );

  const cancelActiveTrialRuns = useCallback(
    (expectedSessionGen: number | null) => {
      const entries = [...activeTrialRunsRef.current.entries()];
      activeTrialRunsRef.current.clear();
      for (const [runId, info] of entries) {
        void API.cancelTrialRun(runId).catch((err: unknown) => {
          if (expectedSessionGen !== null) {
            reportCancelFailure(runId, info.modelId, info.modelGen, expectedSessionGen, err);
          }
        });
      }
    },
    [reportCancelFailure],
  );

  const stop = useCallback(() => {
    const stopGen = sessionGenRef.current + 1;
    sessionGenRef.current = stopGen;
    stoppedGenRef.current = stopGen;
    abortRef.current?.abort();
    abortRef.current = null;
    cancelActiveTrialRuns(stopGen);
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
  }, [cancelActiveTrialRuns]);

  useLayoutEffect(() => {
    mountedProviderRef.current = providerId;
    return () => {
      mountedProviderRef.current = null;
      sessionGenRef.current += 1;
      stoppedGenRef.current = null;
      abortRef.current?.abort();
      abortRef.current = null;
      cancelActiveTrialRuns(null);
      activeBatchIdsRef.current = [];
    };
  }, [providerId, connectionVersion, cancelActiveTrialRuns]);

  const invalidateModel = useCallback((modelId: string) => {
    modelGenRef.current[modelId] = (modelGenRef.current[modelId] ?? 0) + 1;
    setRowStates((prev) => {
      if (!(modelId in prev)) return prev;
      const next = { ...prev };
      delete next[modelId];
      return next;
    });
  }, []);

  const clearResults = useCallback(() => {
    setRowStates({});
  }, []);

  const runModels = useCallback(
    async (models: readonly ProviderModelItem[], runOptions: { isBatch?: boolean } = {}) => {
      const snapshot = [...models];
      if (snapshot.length === 0) return;

      const gen = sessionGenRef.current + 1;
      sessionGenRef.current = gen;
      stoppedGenRef.current = null;
      abortRef.current?.abort();
      cancelActiveTrialRuns(null);
      const controller = new AbortController();
      abortRef.current = controller;
      const signal = controller.signal;
      const isActive = () => sessionGenRef.current === gen && !signal.aborted;

      const isBatch = Boolean(runOptions.isBatch) || snapshot.length > 1;
      activeBatchIdsRef.current = snapshot.map((m) => m.model_id);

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

      const updateRow = (modelId: string, state: ModelTestRowState, expectedModelGen: number) => {
        if (!isActive()) return;
        if ((modelGenRef.current[modelId] ?? 0) !== expectedModelGen) return;
        setRowStates((prev) => ({ ...prev, [modelId]: state }));
      };

      const markCompleted = () => {
        if (!isActive() || !isBatch) return;
        setBatchProgress((prev) => (prev ? { ...prev, completed: Math.min(prev.total, prev.completed + 1) } : prev));
      };

      const runTextOrAudioModel = async (model: ProviderModelItem) => {
        if (!isActive()) return;
        const startModelGen = modelGenRef.current[model.model_id] ?? 0;
        updateRow(
          model.model_id,
          { status: "running", latencyMs: null, errorCode: null, message: null },
          startModelGen,
        );
        const startedAt = Date.now();
        try {
          const result = await API.testProviderModel(providerId, model.model_id, { signal });
          if (!isActive()) return;
          updateRow(model.model_id, rowStateFromModelProbe(result), startModelGen);
        } catch (err) {
          if (!isActive() || isAbortError(err)) return;
          updateRow(
            model.model_id,
            {
              status: "failed",
              latencyMs: Math.max(1, Date.now() - startedAt),
              errorCode: "unknown",
              message: errMsg(err),
            },
            startModelGen,
          );
        } finally {
          markCompleted();
        }
      };

      const runTrialMediaModel = async (model: ProviderModelItem) => {
        if (!isActive()) return;
        const startModelGen = modelGenRef.current[model.model_id] ?? 0;
        updateRow(
          model.model_id,
          { status: "running", latencyMs: null, errorCode: null, message: null },
          startModelGen,
        );
        const startedAt = Date.now();
        let trialRunId: string | null = null;
        try {
          let current = await API.createTrialRun(
            { model_ref: { provider_id: providerId, model_id: model.model_id } },
            {},
          );
          if (!isActive()) {
            const stoppedGen = stoppedGenRef.current;
            void API.cancelTrialRun(current.id).catch((err: unknown) => {
              if (stoppedGen !== null && stoppedGen === gen + 1) {
                reportCancelFailure(current.id, model.model_id, startModelGen, stoppedGen, err);
              }
            });
            return;
          }
          trialRunId = current.id;
          activeTrialRunsRef.current.set(trialRunId, { modelId: model.model_id, modelGen: startModelGen });

          while (current.status !== "succeeded" && current.status !== "failed") {
            const waited = await abortableDelay(pollIntervalMs, signal);
            if (!waited || !isActive()) return;
            current = await API.getTrialRun(current.id, { signal });
            if (!isActive()) return;
          }
          activeTrialRunsRef.current.delete(trialRunId);
          updateRow(model.model_id, rowStateFromTrialRun(current, startedAt), startModelGen);
        } catch (err) {
          if (trialRunId) {
            activeTrialRunsRef.current.delete(trialRunId);
          }
          if (!isActive() || isAbortError(err)) return;
          if (trialRunId) {
            await API.cancelTrialRun(trialRunId).catch((cancelErr: unknown) => {
              reportNonAbortError("model-connection-test:cancel-trial-run", cancelErr);
            });
            if (!isActive()) return;
          }
          const diagnostic = err instanceof ApiRequestError ? err.diagnostic : null;
          if (
            diagnostic &&
            typeof diagnostic === "object" &&
            "error_code" in diagnostic &&
            diagnostic.error_code === "unsupported"
          ) {
            updateRow(
              model.model_id,
              {
                status: "unsupported",
                latencyMs: Math.max(1, Date.now() - startedAt),
                errorCode: "unsupported",
                message: errMsg(err),
              },
              startModelGen,
            );
          } else if (err instanceof ApiRequestError && err.status === 409) {
            updateRow(
              model.model_id,
              { status: "busy", latencyMs: null, errorCode: null, message: errMsg(err) },
              startModelGen,
            );
          } else {
            updateRow(
              model.model_id,
              {
                status: "failed",
                latencyMs: Math.max(1, Date.now() - startedAt),
                errorCode: err instanceof ApiRequestError && err.status === 400 ? "invalid_config" : "unknown",
                message: errMsg(err),
              },
              startModelGen,
            );
          }
        } finally {
          markCompleted();
        }
      };

      const probeTargets = snapshot.filter((m) => m.media_type === "text" || m.media_type === "audio");
      const trialTargets = snapshot.filter((m) => m.media_type !== "text" && m.media_type !== "audio");

      try {
        await Promise.all([
          runBounded(probeTargets, MODEL_TEST_BATCH_CONCURRENCY, isActive, runTextOrAudioModel),
          runBounded(trialTargets, MODEL_TEST_BATCH_CONCURRENCY, isActive, runTrialMediaModel),
        ]);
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
    [providerId, pollIntervalMs, cancelActiveTrialRuns, reportCancelFailure],
  );

  return { rowStates, running, batchProgress, runModels, stop, invalidateModel, clearResults };
}
