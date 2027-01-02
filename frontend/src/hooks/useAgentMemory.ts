import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { API } from "@/api";
import type { MemoryOverview, AgentMemoryScope } from "@/types/agent/agent-memory";
import { errMsg } from "@/utils/async";

export interface AgentMemoryState {
  overview: MemoryOverview | null;
  loading: boolean;
  error: string | null;
  scope: AgentMemoryScope;
  query: string;
  setQuery: (value: string) => void;
  reload: (options?: { resetQuery?: boolean }) => Promise<void>;
  replace: (data: MemoryOverview | ((current: MemoryOverview) => MemoryOverview)) => void;
}

interface LoadedMemory {
  target: AgentMemoryScope;
  data: MemoryOverview | null;
  error: string | null;
}

export function useAgentMemory(scope: AgentMemoryScope): AgentMemoryState {
  const [query, setQueryText] = useState("");
  const queryRef = useRef("");
  const debounce = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const level = scope.level;
  const projectName = scope.level === "project" ? scope.projectName : null;
  const target = useMemo<AgentMemoryScope>(
    () => (level === "user" ? { level: "user" } : { level: "project", projectName: projectName ?? "" }),
    [level, projectName],
  );

  const [loaded, setLoaded] = useState<LoadedMemory | null>(null);
  const [reloadingToken, setReloadingToken] = useState<number | null>(null);
  const tokenRef = useRef(0);
  const requestRef = useRef<{ target: AgentMemoryScope; controller: AbortController } | null>(null);

  const fetchMemory = useCallback(
    async (trackReloading: boolean) => {
      clearTimeout(debounce.current);
      requestRef.current?.controller.abort();
      const controller = new AbortController();
      requestRef.current = { target, controller };
      const token = ++tokenRef.current;
      const search = queryRef.current;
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

  const resetQuery = useCallback(() => {
    clearTimeout(debounce.current);
    queryRef.current = "";
    setQueryText("");
  }, []);

  const setQuery = useCallback((value: string) => {
    setQueryText(value);
    const next = value.trim();
    if (next === queryRef.current) return;
    queryRef.current = next;
    clearTimeout(debounce.current);
    if (next) debounce.current = setTimeout(() => void fetchMemory(false), 250);
    else void fetchMemory(false);
  }, [fetchMemory]);

  const reload = useCallback((options?: { resetQuery?: boolean }) => {
    if (options?.resetQuery) resetQuery();
    return fetchMemory(true);
  }, [fetchMemory, resetQuery]);

  useEffect(() => {
    void fetchMemory(false);
    return () => {
      clearTimeout(debounce.current);
      requestRef.current?.controller.abort();
    };
  }, [fetchMemory]);

  const current = loaded !== null && loaded.target === target ? loaded : null;
  return {
    overview: current?.data ?? null,
    loading: current === null || reloadingToken !== null,
    error: current?.error ?? null,
    scope: target,
    query,
    setQuery,
    reload,
    replace: (data) => {
      const request = requestRef.current;
      if (request?.target !== target) return;
      request.controller.abort();
      if (typeof data !== "function") resetQuery();
      setReloadingToken(null);
      setLoaded((previous) => {
        if (typeof data !== "function") return { target, data, error: null };
        if (previous?.target !== target || !previous.data) return previous;
        return { ...previous, data: data(previous.data) };
      });
    },
  };
}
