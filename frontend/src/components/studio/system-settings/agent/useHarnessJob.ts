import { useCallback, useSyncExternalStore } from "react";
import { useTranslation } from "react-i18next";
import { API } from "@/api";
import i18n from "@/i18n";
import { useAppStore } from "@/stores/app-store";
import { useHarnessStatusStore } from "@/stores/harness-status-store";
import type { CliEngineStatus, CliJob } from "@/types";
import { errMsg } from "@/utils/async";

export function isHarnessJobRunning(job?: CliJob | null) {
  return !!job && !["completed", "cancelled", "failed"].includes(job.phase);
}

const running = isHarnessJobRunning;

const idle = { pending: false, error: "" };
type OnCompleted = () => Promise<void>;

// Several Agent cards and an open dialog can observe the same Harness.
const watchers = new Map<string, ReturnType<typeof watchHarness>>();

function watchHarness(kind: string) {
  const { sessionVersion, setEngineJob, loadStatus } = useHarnessStatusStore.getState();
  const listeners = new Map<() => void, OnCompleted | undefined>();
  let state = idle;
  let controller: AbortController | undefined;
  let timer: ReturnType<typeof setTimeout> | undefined;

  const engine = () => useHarnessStatusStore.getState().engines.find(item => item.engine_kind === kind);
  const current = () => useHarnessStatusStore.getState().sessionVersion === sessionVersion;
  function notify(next: typeof idle) {
    state = next;
    for (const listener of listeners.keys()) listener();
  }

  function accept(next: CliJob | null) {
    const name = engine()?.display_name;
    setEngineJob(kind, next);
    if (running(next)) return;
    void loadStatus();
    if (next?.phase === "completed") {
      const key = next.action === "install" ? "dashboard:agent_cli_job_installed" : "dashboard:agent_cli_job_updated";
      useAppStore.getState().pushToast(i18n.t(key, { name }), "success");
      for (const complete of new Set(listeners.values())) void complete?.();
    } else if (next?.phase === "cancelled") {
      useAppStore.getState().pushToast(i18n.t("dashboard:agent_cli_cancelled"));
    }
  }

  function stop() {
    clearTimeout(timer);
    controller?.abort();
    controller = undefined;
  }

  function schedule(delay: number) {
    if (!listeners.size || state.pending || controller || !running(engine()?.job)) return;
    controller = new AbortController();
    const { signal } = controller;
    const poll = async () => {
      try {
        const next = await API.getAgentCliJob(kind, signal);
        if (signal.aborted || !current()) return;
        notify(idle);
        accept(next);
      } catch (error) {
        if (signal.aborted || !current()) return;
        notify({ pending: false, error: errMsg(error) });
      }
      controller = undefined;
      schedule(1000);
    };
    timer = setTimeout(() => void poll(), delay);
  }

  async function act() {
    const status = engine();
    if (!status || state.pending) return;
    stop();
    notify({ pending: true, error: "" });
    try {
      const job = status.job;
      const next = job && running(job)
        ? await API.cancelAgentCliJob(kind, job.id)
        : await API.startAgentCliJob(kind, status.installed ? "update" : "install");
      if (!current()) return;
      accept(next);
      notify(idle);
    } catch (error) {
      if (!current()) return;
      notify({ pending: false, error: errMsg(error) });
      void loadStatus();
    } finally {
      if (!listeners.size && watchers.get(kind) === watcher) watchers.delete(kind);
      else schedule(700);
    }
  }

  const watcher = {
    act,
    snapshot: () => state,
    subscribe(listener: () => void, active: boolean, complete?: OnCompleted) {
      listeners.set(listener, complete);
      if (active) schedule(700);
      return () => {
        listeners.delete(listener);
        if (listeners.size) return;
        stop();
        if (!state.pending || !current()) watchers.delete(kind);
      };
    },
  };
  return watcher;
}

export function useHarnessJob(engine?: CliEngineStatus, onCompleted?: OnCompleted) {
  const { t } = useTranslation("dashboard");
  const kind = engine?.engine_kind;
  const job = engine?.job;
  const active = running(job);
  const subscribe = useCallback((listener: () => void) => {
    if (!kind) return () => {};
    const watcher = watchers.get(kind) ?? watchHarness(kind);
    watchers.set(kind, watcher);
    return watcher.subscribe(listener, active, onCompleted);
  }, [kind, onCompleted, active]);
  const { pending, error } = useSyncExternalStore(subscribe, () => kind ? watchers.get(kind)?.snapshot() ?? idle : idle);
  return {
    active, pending,
    phase: active && job ? t(`agent_cli_phase_${job.phase}`) : null,
    error: error || (job?.error && [t(`agent_cli_error_${job.error}`), job.detail].filter(Boolean).join(" ")),
    disabled: pending || job?.phase === "publish",
    act: () => { if (kind) void watchers.get(kind)?.act(); },
  };
}
