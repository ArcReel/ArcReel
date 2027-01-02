import { useEffect, useRef } from "react";
import { selectNeedsFastPolling, useTasksStore } from "@/stores/tasks-store";
import { materialsApi } from "@/api/materials";
import { voidCall } from "@/utils/async";
import { isDocumentHidden } from "./document-visibility";

const FAST_POLL_INTERVAL_MS = 3000;
const IDLE_POLL_INTERVAL_MS = 30000;
const OFFLINE_BACKOFF_MAX_MS = 30000;

/**
 * 计算下一次任务轮询间隔：
 * - 离线/连续失败时按 3s → 6s → 12s → 24s → 30s 指数退避，避免断网期间持续打满带宽；
 * - 恢复在线（或首次请求成功）后立即归零，活跃任务按 3s、空闲按 30s 轮询。
 */
export function computeTaskPollDelayMs(
  connected: boolean,
  needsFastPolling: boolean,
  consecutiveFailures: number,
): number {
  if (!connected && consecutiveFailures > 0) {
    return Math.min(FAST_POLL_INTERVAL_MS * 2 ** (consecutiveFailures - 1), OFFLINE_BACKOFF_MAX_MS);
  }
  return needsFastPolling ? FAST_POLL_INTERVAL_MS : IDLE_POLL_INTERVAL_MS;
}

export function useTaskRefresh(projectName?: string | null, enabled = true): void {
  const setRefreshScope = useTasksStore((s) => s.setRefreshScope);
  const refreshTasks = useTasksStore((s) => s.refreshTasks);
  useEffect(() => {
    if (!enabled || projectName) return;
    const stream = materialsApi.subscribe(() => {
      voidCall(refreshTasks());
      window.dispatchEvent(new Event("global-materials-change"));
    });
    return () => stream.close();
  }, [enabled, projectName, refreshTasks]);
  const pendingVisiblePollRef = useRef(false);

  useEffect(() => {
    if (!enabled) {
      setRefreshScope(null);
      pendingVisiblePollRef.current = false;
      return;
    }

    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | null = null;
    let prevNeedsFast = true;

    const clearTimer = () => {
      if (timer !== null) {
        clearTimeout(timer);
        timer = null;
      }
    };

    const scheduleNext = () => {
      clearTimer();
      if (cancelled) return;
      const state = useTasksStore.getState();
      const delayMs = computeTaskPollDelayMs(
        state.connected,
        selectNeedsFastPolling(state),
        state.consecutiveFailures,
      );
      timer = setTimeout(() => {
        timer = null;
        if (cancelled) return;
        if (isDocumentHidden()) {
          pendingVisiblePollRef.current = true;
          return;
        }
        pendingVisiblePollRef.current = false;
        void refreshTasks().finally(() => {
          if (!cancelled) scheduleNext();
        });
      }, delayMs);
    };

    const triggerNow = () => {
      clearTimer();
      if (isDocumentHidden()) {
        pendingVisiblePollRef.current = true;
        return;
      }
      pendingVisiblePollRef.current = false;
      void refreshTasks().finally(() => {
        if (!cancelled) scheduleNext();
      });
    };

    setRefreshScope({ projectName: projectName ?? null });
    triggerNow();

    const unsubscribe = useTasksStore.subscribe((state) => {
      if (cancelled) return;
      const nextNeedsFast = selectNeedsFastPolling(state);
      if (nextNeedsFast && !prevNeedsFast) {
        prevNeedsFast = nextNeedsFast;
        triggerNow();
        return;
      }
      prevNeedsFast = nextNeedsFast;
    });

    const onVisibilityChange = () => {
      if (document.visibilityState === "visible" && pendingVisiblePollRef.current) {
        triggerNow();
      }
    };
    const onOnline = () => {
      if (!useTasksStore.getState().connected) {
        triggerNow();
      }
    };
    if (typeof document !== "undefined") {
      document.addEventListener("visibilitychange", onVisibilityChange);
    }
    if (typeof window !== "undefined") {
      window.addEventListener("online", onOnline);
    }

    return () => {
      cancelled = true;
      clearTimer();
      unsubscribe();
      if (typeof document !== "undefined") {
        document.removeEventListener("visibilitychange", onVisibilityChange);
      }
      if (typeof window !== "undefined") {
        window.removeEventListener("online", onOnline);
      }
      setRefreshScope(null);
      pendingVisiblePollRef.current = false;
    };
  }, [projectName, enabled, setRefreshScope, refreshTasks]);
}
