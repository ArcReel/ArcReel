import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";

import { useDebouncedValue } from "./useDebouncedValue";
import { API } from "@/api";
import type { MemoryOverview, AgentMemoryScope } from "@/types/agent/agent-memory";
import { errMsg } from "@/utils/async";

export interface AgentMemoryState {
  overview: MemoryOverview | null;
  loading: boolean;
  error: string | null;
  scope: AgentMemoryScope;
  reload: () => Promise<void>;
  replace: (data: MemoryOverview | ((current: MemoryOverview) => MemoryOverview)) => void;
}

interface LoadedMemory {
  target: AgentMemoryScope;
  data: MemoryOverview | null;
  error: string | null;
}

export function useAgentMemory(scope: AgentMemoryScope, query = ""): AgentMemoryState {
  const q = useDebouncedValue(query.trim());
  const level = scope.level;
  const projectName = scope.level === "project" ? scope.projectName : null;
  const target = useMemo<AgentMemoryScope>(
    () => (level === "user" ? { level: "user" } : { level: "project", projectName: projectName ?? "" }),
    [level, projectName],
  );

  const [loaded, setLoaded] = useState<LoadedMemory | null>(null);
  const [reloadingToken, setReloadingToken] = useState<number | null>(null);
  const tokenRef = useRef(0);
  const trimmedQuery = query.trim();
  const queryRef = useRef(trimmedQuery);
  useLayoutEffect(() => {
    queryRef.current = trimmedQuery;
  }, [trimmedQuery]);
  const requestRef = useRef<{ target: AgentMemoryScope; controller: AbortController } | null>(null);

  const fetchMemory = useCallback(
    async (trackReloading: boolean, activeQuery?: string) => {
      requestRef.current?.controller.abort();
      const controller = new AbortController();
      requestRef.current = { target, controller };
      const token = ++tokenRef.current;
      const search = activeQuery ?? queryRef.current;
      if (trackReloading) setReloadingToken(token);
      try {
        const next = await API.getMemoryFacts(target, { signal: controller.signal, q: search });
        if (controller.signal.aborted || search !== queryRef.current) return;
        setLoaded({ target, data: next, error: null });
      } catch (err) {
        if (controller.signal.aborted || search !== queryRef.current) return;
        const error = errMsg(err);
        setLoaded((previous) => ({ target, data: previous?.target === target ? previous.data : null, error }));
      } finally {
        setReloadingToken((current) => (current === token ? null : current));
      }
    },
    [target],
  );

  const reload = useCallback(() => fetchMemory(true), [fetchMemory]);

  useEffect(() => {
    void fetchMemory(false, q);
    return () => requestRef.current?.controller.abort();
  }, [fetchMemory, q]);

  const current = loaded !== null && loaded.target === target ? loaded : null;
  return {
    overview: current?.data ?? null,
    loading: current === null || reloadingToken !== null,
    error: current?.error ?? null,
    scope: target,
    reload,
    replace: (data) => {
      const request = requestRef.current;
      if (request?.target !== target) return;
      request.controller.abort();
      setReloadingToken(null);
      setLoaded((previous) => {
        if (typeof data !== "function") return { target, data, error: null };
        if (previous?.target !== target || !previous.data) return previous;
        return { ...previous, data: data(previous.data) };
      });
    },
  };
}
