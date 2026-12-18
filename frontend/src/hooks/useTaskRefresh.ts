import { useEffect, useRef } from "react";
import { selectNeedsFastPolling, useTasksStore } from "@/stores/tasks-store";
import { materialsApi } from "@/api/materials";
import { voidCall } from "@/utils/async";

const FAST_POLL_INTERVAL_MS = 3000;
const IDLE_POLL_INTERVAL_MS = 30000;

function isDocumentHidden(): boolean {
  return typeof document !== "undefined" && document.visibilityState === "hidden";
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
  const needsFastPolling = useTasksStore(selectNeedsFastPolling);
  const prevNeedsFastPollingRef = useRef(true);
  const pendingVisiblePollRef = useRef(false);

  useEffect(() => {
    if (!enabled) {
      setRefreshScope(null);
      pendingVisiblePollRef.current = false;
      return;
    }

    setRefreshScope({ projectName: projectName ?? null });
    if (isDocumentHidden()) {
      pendingVisiblePollRef.current = true;
    } else {
      pendingVisiblePollRef.current = false;
      voidCall(refreshTasks());
    }

    return () => {
      setRefreshScope(null);
      pendingVisiblePollRef.current = false;
    };
  }, [projectName, enabled, setRefreshScope, refreshTasks]);

  useEffect(() => {
    if (!enabled) return;

    const triggerWhenVisible = () => {
      if (isDocumentHidden()) {
        pendingVisiblePollRef.current = true;
        return;
      }
      pendingVisiblePollRef.current = false;
      voidCall(refreshTasks());
    };

    const wasFast = prevNeedsFastPollingRef.current;
    prevNeedsFastPollingRef.current = needsFastPolling;
    if (needsFastPolling && !wasFast) {
      triggerWhenVisible();
    }

    const intervalMs = needsFastPolling ? FAST_POLL_INTERVAL_MS : IDLE_POLL_INTERVAL_MS;
    const timer = setInterval(triggerWhenVisible, intervalMs);
    const onVisibilityChange = () => {
      if (document.visibilityState === "visible" && pendingVisiblePollRef.current) {
        pendingVisiblePollRef.current = false;
        voidCall(refreshTasks());
      }
    };
    if (typeof document !== "undefined") {
      document.addEventListener("visibilitychange", onVisibilityChange);
    }

    return () => {
      clearInterval(timer);
      if (typeof document !== "undefined") {
        document.removeEventListener("visibilitychange", onVisibilityChange);
      }
    };
  }, [enabled, needsFastPolling, refreshTasks]);
}
