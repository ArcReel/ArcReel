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
  const [reloadingToken, setReloadingToken] = useState<number | null>(null);
  const tokenRef = useRef(0);
  const abortRef = useRef<AbortController | null>(null);

  const fetchMemory = useCallback(
    async (trackReloading: boolean) => {
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;
      const token = ++tokenRef.current;
      if (trackReloading) setReloadingToken(token);
      try {
        const next = await API.getAgentMemory(target, { signal: controller.signal });
        if (controller.signal.aborted) return;
        setLoaded({ target, data: next, error: null });
      } catch (err) {
        if (controller.signal.aborted) return;
        const error = errMsg(err);
        setLoaded((previous) => ({ target, data: previous?.target === target ? previous.data : null, error }));
      } finally {
        setReloadingToken((current) => (current === token ? null : current));
      }
    },
    [target],
  );

  const reload = useCallback(() => fetchMemory(true), [fetchMemory]);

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
    void fetchMemory(false);
    return () => abortRef.current?.abort();
  }, [fetchMemory]);

  const current = loaded !== null && loaded.target === target ? loaded : null;
  return {
    overview: current?.data ?? null,
    loading: current === null || reloadingToken !== null,
    error: current?.error ?? null,
    scope: target,
    reload,
    forget,
  };
}
