import { useMemo } from "react";
import { create } from "zustand";
import { API } from "@/api";
import type { CliEngineStatus, CliJob } from "@/types";
import { errMsg } from "@/utils/async";
import { useAuthStore } from "./auth-store";

interface HarnessStatusState {
  sessionVersion: number;
  engines: CliEngineStatus[];
  loading: boolean;
  checkingUpdates: boolean;
  initialized: boolean;
  error: string | null;
  jobEpochs: Record<string, number>;
  loadStatus: (options?: { signal?: AbortSignal }) => Promise<boolean>;
  checkUpdates: (options?: { force?: boolean; signal?: AbortSignal }) => Promise<boolean>;
  setEngineJob: (kind: string, job: CliJob | null) => void;
  updateEngine: (engine: CliEngineStatus) => void;
  reset: () => void;
}

function initialState() {
  return {
    sessionVersion: useAuthStore.getState().sessionVersion,
    engines: [],
    loading: false,
    checkingUpdates: false,
    initialized: false,
    error: null,
    jobEpochs: {},
  };
}

const SUCCESS_CACHE_TTL_MS = 6 * 60 * 60 * 1000;
const FAILED_CACHE_TTL_MS = 60 * 1000;

function isCheckFresh(engine: CliEngineStatus, now: number): boolean {
  if (!engine.checked_at) return false;
  const checkedAt = Date.parse(engine.checked_at);
  if (Number.isNaN(checkedAt)) return false;
  const ttl = engine.update_status === "check_failed" ? FAILED_CACHE_TTL_MS : SUCCESS_CACHE_TTL_MS;
  return now - checkedAt < ttl;
}

export const useHarnessStatusStore = create<HarnessStatusState>((set, get) => {
  let loadId = 0;
  let checkId = 0;
  let statusWriteSeq = 0;
  let pendingCheck: Promise<boolean> | null = null;

  function merge(
    engines: CliEngineStatus[],
    snapshot: HarnessStatusState,
    source: "status" | "check",
    snapshotStatusSeq: number,
  ) {
    const current = get();
    const preserveInUse = source === "check" && statusWriteSeq !== snapshotStatusSeq;
    const merged = engines.map((engine) => {
      const kind = engine.engine_kind;
      const local = current.engines.find(item => item.engine_kind === kind);
      if (!local) return engine;
      if (preserveInUse && local.in_use !== engine.in_use) {
        engine = { ...engine, in_use: local.in_use };
      }
      // Polls and path edits can finish while a list or update check is in flight.
      if (current.jobEpochs[kind] !== snapshot.jobEpochs[kind]) {
        if (local.explicit_path !== engine.explicit_path || local.job?.phase === "completed") return local;
        engine = { ...engine, job: local.job };
      }
      // A local status read can still contain the cache from before a parallel check.
      const previous = snapshot.engines.find(item => item.engine_kind === kind);
      if (local.version === engine.version && local.checked_at && local.checked_at !== previous?.checked_at &&
          (!engine.checked_at || Date.parse(local.checked_at) > Date.parse(engine.checked_at))) {
        return { ...engine, checked_at: local.checked_at, latest_version: local.latest_version, update_status: local.update_status };
      }
      return engine;
    });
    if (source === "status") statusWriteSeq += 1;
    set({ engines: merged, initialized: true, error: null });
  }

  async function check(force: boolean, signal?: AbortSignal) {
    const id = ++checkId;
    const snapshot = get();
    const snapshotStatusSeq = statusWriteSeq;
    set({ checkingUpdates: true });
    try {
      const { engines } = await API.checkAgentCliUpdates({ force, signal });
      if (id !== checkId || signal?.aborted) return false;
      merge(engines, snapshot, "check", snapshotStatusSeq);
      return true;
    } catch {
      // Offline checks leave the last known local installation usable.
      return false;
    } finally {
      if (id === checkId) {
        pendingCheck = null;
        set({ checkingUpdates: false });
      }
    }
  }

  return {
    ...initialState(),
    async loadStatus({ signal } = {}) {
      const id = ++loadId;
      const snapshot = get();
      const snapshotStatusSeq = statusWriteSeq;
      set({ loading: true, error: null });
      try {
        const { engines } = await API.listAgentCliStatuses({ signal });
        if (id !== loadId || signal?.aborted) return false;
        merge(engines, snapshot, "status", snapshotStatusSeq);
        return true;
      } catch (error) {
        if (id === loadId && !signal?.aborted) set({ error: errMsg(error) });
        return false;
      } finally {
        if (id === loadId) set({ loading: false });
      }
    },
    checkUpdates({ force = false, signal } = {}) {
      const { initialized, engines } = get();
      if (!force) {
        const now = Date.now();
        const installed = engines.filter(engine => engine.installed);
        if (initialized && (installed.length === 0 || installed.every(engine => isCheckFresh(engine, now)))) {
          return Promise.resolve(true);
        }
        if (get().checkingUpdates && pendingCheck) return pendingCheck;
      }
      pendingCheck = check(force, signal);
      return pendingCheck;
    },
    setEngineJob(kind, job) {
      const engine = get().engines.find(item => item.engine_kind === kind);
      if (engine) get().updateEngine({ ...engine, job });
    },
    updateEngine(engine) {
      const kind = engine.engine_kind;
      set(({ engines, jobEpochs }) => ({
        engines: engines.map(item => item.engine_kind === kind ? engine : item),
        jobEpochs: { ...jobEpochs, [kind]: (jobEpochs[kind] ?? 0) + 1 },
      }));
    },
    reset() {
      ++loadId;
      ++checkId;
      statusWriteSeq = 0;
      pendingCheck = null;
      set(initialState());
    },
  };
});

useAuthStore.subscribe((state, previous) => {
  if (state.sessionVersion !== previous.sessionVersion) useHarnessStatusStore.getState().reset();
});

export function selectInUseHarnessUpdates(engines: CliEngineStatus[]) {
  return engines.filter(engine => engine.in_use && engine.update_status === "update_available");
}

export function useInUseHarnessUpdates() {
  const engines = useHarnessStatusStore(state => state.engines);
  return useMemo(() => selectInUseHarnessUpdates(engines), [engines]);
}

export function useHarnessUpdateForEngine(engineKind?: string) {
  return useHarnessStatusStore(state => state.engines.find(engine =>
    engine.engine_kind === engineKind && engine.in_use && engine.update_status === "update_available"
  ));
}
