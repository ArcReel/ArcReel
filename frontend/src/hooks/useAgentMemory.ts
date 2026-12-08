import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { API } from "@/api";
import type { AgentMemoryOverview, AgentMemoryScope } from "@/types/agent/agent-memory";
import { errMsg } from "@/utils/async";

export interface AgentMemoryState {
  overview: AgentMemoryOverview | null;
  loading: boolean;
  error: string | null;
  scope: AgentMemoryScope;
  reload: () => Promise<void>;
  forget: (filename?: string) => void;
}

function withoutMemoryFile(data: AgentMemoryOverview, filename?: string): AgentMemoryOverview {
  const kept = (name: string) => filename !== undefined && name !== filename;
  return {
    ...data,
    files: data.files.filter((file) => kept(file.name)),
    index: kept(data.index.filename ?? "MEMORY.md") ? data.index : { ...data.index, exists: false },
    log: data.log && !kept(data.log.filename || "log.md") ? { ...data.log, exists: false } : data.log,
  };
}

interface LoadedMemory {
  target: AgentMemoryScope;
  data: AgentMemoryOverview | null;
  error: string | null;
}

export function useAgentMemory(scope: AgentMemoryScope): AgentMemoryState {
  const level = scope.level;
  const projectName = scope.level === "project" ? scope.projectName : null;
  const target = useMemo<AgentMemoryScope>(
    () => (level === "user" ? { level: "user" } : { level: "project", projectName: projectName ?? "" }),
    [level, projectName],
  );

  const [loaded, setLoaded] = useState<LoadedMemory | null>(null);
  const [loading, setLoading] = useState(true);
  const abortRef = useRef<AbortController | null>(null);

  const reload = useCallback(async () => {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setLoading(true);
    try {
      const next = await API.getAgentMemory(target, { signal: controller.signal });
      if (controller.signal.aborted) return;
      setLoaded({ target, data: next, error: null });
    } catch (err) {
      if (controller.signal.aborted) return;
      const error = errMsg(err);
      setLoaded((previous) => ({ target, data: previous?.target === target ? previous.data : null, error }));
    } finally {
      // react-doctor-disable-next-line react-doctor/no-loading-flag-reset-outside-finally -- 复位已在 finally 中；条件只让被作废的一轮把复位交给接管方
      if (!controller.signal.aborted) setLoading(false);
    }
  }, [target]);

  const forget = useCallback(
    (filename?: string) => {
      setLoaded((previous) =>
        previous?.target === target && previous.data
          ? { ...previous, data: withoutMemoryFile(previous.data, filename) }
          : previous,
      );
    },
    [target],
  );

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- 挂载时拉一次，reload 同步点亮加载态，属于受控的初始化加载
    void reload();
    return () => abortRef.current?.abort();
  }, [reload]);

  const current = loaded !== null && loaded.target === target ? loaded : null;
  return {
    overview: current?.data ?? null,
    loading: current === null || loading,
    error: current?.error ?? null,
    scope: target,
    reload,
    forget,
  };
}
