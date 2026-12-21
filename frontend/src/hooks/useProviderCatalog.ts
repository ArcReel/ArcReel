import { useCallback, useEffect, useRef, useState } from "react";
import { readCustomProviders, readProviders } from "@/utils/providers/catalog-requests";
import { useConfigStatusStore } from "@/stores/config-status-store";
import type { CustomProviderInfo, ProviderInfo } from "@/types";
import { errMsg, voidCall } from "@/utils/async";

export type CatalogRefreshResult =
  | { status: "ok"; customProviders: CustomProviderInfo[] }
  | { status: "aborted" }
  | { status: "failed" };

export interface ProviderCatalog {
  providers: ProviderInfo[];
  customProviders: CustomProviderInfo[];
  loading: boolean;
  error: string | null;
  reload: () => void;
  refresh: () => Promise<CatalogRefreshResult>;
}

export function useProviderCatalog(language: string): ProviderCatalog {
  const [providers, setProviders] = useState<ProviderInfo[]>([]);
  const [customProviders, setCustomProviders] = useState<CustomProviderInfo[]>([]);
  const [loadingToken, setLoadingToken] = useState<number | null>(0);
  const [error, setError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);

  const tokenRef = useRef(0);
  const abortRef = useRef<AbortController | null>(null);
  const hasLoadedRef = useRef(false);

  const load = useCallback(async (silent: boolean, fresh = false): Promise<CatalogRefreshResult> => {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    const token = ++tokenRef.current;
    if (!silent) {
      setLoadingToken(token);
      setError(null);
    } else {
      setLoadingToken((current) => (current !== null ? token : null));
    }
    try {
      const [presetRes, customRes] = await Promise.all([
        readProviders(language, fresh),
        readCustomProviders(language, fresh),
      ]);
      if (controller.signal.aborted) return { status: "aborted" };
      setProviders(presetRes);
      setCustomProviders(customRes);
      hasLoadedRef.current = true;
      setError(null);
      void useConfigStatusStore.getState().refresh({ providers: presetRes, customProviders: customRes });
      return { status: "ok", customProviders: customRes };
    } catch (err) {
      if (controller.signal.aborted) return { status: "aborted" };
      if (!silent || !hasLoadedRef.current) setError(errMsg(err));
      return { status: "failed" };
    } finally {
      if (tokenRef.current === token) {
        setLoadingToken((current) => (current === token || current === 0 ? null : current));
      }
    }
  }, [language]);

  const refresh = useCallback(() => load(true, true), [load]);
  const reload = useCallback(() => setReloadKey((k) => k + 1), []);

  const loadedKeyRef = useRef<number | null>(null);
  useEffect(() => {
    const silent = hasLoadedRef.current && loadedKeyRef.current === reloadKey;
    loadedKeyRef.current = reloadKey;
    voidCall(load(silent, reloadKey > 0));
    return () => abortRef.current?.abort();
  }, [reloadKey, language, load]);

  return { providers, customProviders, loading: loadingToken !== null, error, reload, refresh };
}
