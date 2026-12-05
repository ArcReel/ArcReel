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
  const modelGenRef = useRef<Record<string, number>>({});
  const mountedProviderRef = useRef<string | null>(providerId);
  const abortRef = useRef<AbortController | null>(null);
  const activeTrialRunRef = useRef<{ runId: string; modelId: string; modelGen: number } | null>(null);
  const pendingCancelRunIdsRef = useRef<Set<string>>(new Set());
  const inFlightCancelsRef = useRef<
    Map<string, Promise<{ state: "released" } | { state: "settling" } | { state: "failed"; error: string }>>
  >(new Map());
  const activeBatchIdsRef = useRef<readonly string[]>([]);

  const requestCancelTrialRun = useCallback(
    (runId: string): Promise<{ state: "released" } | { state: "settling" } | { state: "failed"; error: string }> => {
      pendingCancelRunIdsRef.current.add(runId);
      const existing = inFlightCancelsRef.current.get(runId);
      if (existing) return existing;
      const promise = API.cancelTrialRun(runId)
        .then((): { state: "released" } => {
          pendingCancelRunIdsRef.current.delete(runId);
          return { state: "released" };
        })
        .catch(
          async (
            err: unknown,
          ): Promise<{ state: "released" } | { state: "settling" } | { state: "failed"; error: string }> => {
            if (err instanceof ApiRequestError && err.status === 404) {
              try {
                const info = await API.getTrialRun(runId);
                if (info.status === "succeeded" || info.status === "failed") {
                  pendingCancelRunIdsRef.current.delete(runId);
                  return { state: "released" };
                }
                return { state: "settling" };
              } catch (probeErr: unknown) {
                if (probeErr instanceof ApiRequestError && probeErr.status === 404) {
                  pendingCancelRunIdsRef.current.delete(runId);
                  return { state: "released" };
                }
                return { state: "failed", error: errMsg(probeErr) };
              }
            }
            return { state: "failed", error: errMsg(err) };
          },
        )
        .finally(() => {
          inFlightCancelsRef.current.delete(runId);
        });
      inFlightCancelsRef.current.set(runId, promise);
      return promise;
    },
    [],
  );

  const waitForSettlingRunRelease = useCallback(
    async (runId: string, signal: AbortSignal): Promise<string | null> => {
      while (!signal.aborted) {
        const waited = await abortableDelay(pollIntervalMs, signal);
        if (!waited || signal.aborted) return null;
        try {
          const info = await API.getTrialRun(runId, { signal });
          if (info.status === "succeeded" || info.status === "failed") {
            pendingCancelRunIdsRef.current.delete(runId);
            return null;
          }
        } catch (err: unknown) {
          if (isAbortError(err)) return null;
          if (err instanceof ApiRequestError && err.status === 404) {
            pendingCancelRunIdsRef.current.delete(runId);
            return null;
          }
          return errMsg(err);
        }
      }
      return null;
    },
    [pollIntervalMs],
  );

  const flushPendingCancellations = useCallback(
    async (signal?: AbortSignal): Promise<string | null> => {
      const ids = [...pendingCancelRunIdsRef.current];
      if (ids.length === 0) return null;
      const errors = await Promise.all(
        ids.map(async (id) => {
          const outcome = await requestCancelTrialRun(id);
          if (outcome.state === "released") return null;
          if (outcome.state === "settling") {
            if (signal && !signal.aborted) {
              return waitForSettlingRunRelease(id, signal);
            }
            return null;
          }
          return outcome.error;
        }),
      );
      return errors.find((msg): msg is string => msg !== null) ?? null;
    },
    [requestCancelTrialRun, waitForSettlingRunRelease],
  );

  const cancelActiveTrialRun = useCallback((): {
    active: { runId: string; modelId: string; modelGen: number } | null;
    promise: Promise<string | null>;
  } => {
    const active = activeTrialRunRef.current;
    activeTrialRunRef.current = null;
    if (active) {
      pendingCancelRunIdsRef.current.add(active.runId);
    }
    return { active, promise: flushPendingCancellations() };
  }, [flushPendingCancellations]);

  const stop = useCallback(() => {
    const stopGen = sessionGenRef.current + 1;
    sessionGenRef.current = stopGen;
    abortRef.current?.abort();
    abortRef.current = null;
    const { active, promise: cancelPromise } = cancelActiveTrialRun();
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
    if (active) {
      void cancelPromise.then((cancelError) => {
        if (
          !cancelError ||
          sessionGenRef.current !== stopGen ||
          mountedProviderRef.current !== providerId ||
          (modelGenRef.current[active.modelId] ?? 0) !== active.modelGen
        ) {
          return;
        }
        setRowStates((prev) => ({
          ...prev,
          [active.modelId]: {
            status: "failed",
            latencyMs: null,
            errorCode: "network_error",
            message: cancelError,
            trialRunId: active.runId,
          },
        }));
      });
    }
  }, [providerId, cancelActiveTrialRun]);

  useEffect(() => {
    mountedProviderRef.current = providerId;
    return () => {
      mountedProviderRef.current = null;
      sessionGenRef.current += 1;
      abortRef.current?.abort();
      abortRef.current = null;
      void cancelActiveTrialRun().promise;
      activeBatchIdsRef.current = [];
    };
  }, [providerId, cancelActiveTrialRun]);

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
      abortRef.current?.abort();
      void cancelActiveTrialRun().promise;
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

      const updateRow = (modelId: string, state: ModelTestRowState, expectedModelGen?: number) => {
        if (!isActive()) return;
        if (expectedModelGen !== undefined && (modelGenRef.current[modelId] ?? 0) !== expectedModelGen) return;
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
          {
            status: "running",
            latencyMs: null,
            errorCode: null,
            message: null,
          },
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
          {
            status: "running",
            latencyMs: null,
            errorCode: null,
            message: null,
          },
          startModelGen,
        );
        const startedAt = Date.now();
        let trialRunId: string | null = null;
        try {
          const pendingCancelError = await flushPendingCancellations(signal);
          if (!isActive()) return;
          if (pendingCancelError) {
            updateRow(
              model.model_id,
              {
                status: "busy",
                latencyMs: null,
                errorCode: null,
                message: pendingCancelError,
              },
              startModelGen,
            );
            return;
          }
          let current = await API.createTrialRun(
            { model_ref: { provider_id: providerId, model_id: model.model_id } },
            {},
          );
          if (!isActive()) {
            const lateCancelOutcome = await requestCancelTrialRun(current.id);
            if (
              lateCancelOutcome.state === "failed" &&
              sessionGenRef.current === gen + 1 &&
              mountedProviderRef.current === providerId &&
              (modelGenRef.current[model.model_id] ?? 0) === startModelGen
            ) {
              setRowStates((prev) => ({
                ...prev,
                [model.model_id]: {
                  status: "failed",
                  latencyMs: null,
                  errorCode: "network_error",
                  message: lateCancelOutcome.error,
                  trialRunId: current.id,
                },
              }));
            }
            return;
          }
          trialRunId = current.id;
          activeTrialRunRef.current = { runId: current.id, modelId: model.model_id, modelGen: startModelGen };

          while (current.status !== "succeeded" && current.status !== "failed") {
            const waited = await abortableDelay(pollIntervalMs, signal);
            if (!waited || !isActive()) return;
            current = await API.getTrialRun(current.id, { signal });
            if (!isActive()) return;
          }
          if (activeTrialRunRef.current?.runId === trialRunId) {
            activeTrialRunRef.current = null;
          }
          updateRow(model.model_id, rowStateFromTrialRun(current, startedAt), startModelGen);
        } catch (err) {
          if (trialRunId && activeTrialRunRef.current?.runId === trialRunId) {
            activeTrialRunRef.current = null;
          }
          if (!isActive() || isAbortError(err)) return;
          if (trialRunId) {
            await requestCancelTrialRun(trialRunId);
          }
          if (!isActive()) return;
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
              {
                status: "busy",
                latencyMs: null,
                errorCode: null,
                message: errMsg(err),
              },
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
    [providerId, pollIntervalMs, cancelActiveTrialRun, flushPendingCancellations, requestCancelTrialRun],
  );

  return { rowStates, running, batchProgress, runModels, stop, invalidateModel, clearResults };
}
