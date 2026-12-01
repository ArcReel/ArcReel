import { useEffect, useState } from "react";
import { API } from "@/api";
import type { TextModelCapabilitiesResponse } from "@/types";
import { voidCall } from "@/utils/async";

const capabilitiesCache = new Map<string, TextModelCapabilitiesResponse>();

export function clearTextModelCapabilitiesCache(): void {
  capabilitiesCache.clear();
}

export function useTextModelCapabilities(backend: string): {
  capabilities: TextModelCapabilitiesResponse | null;
} {
  const cached = backend ? (capabilitiesCache.get(backend) ?? null) : null;
  const [answer, setAnswer] = useState<{
    backend: string;
    capabilities: TextModelCapabilitiesResponse;
  } | null>(null);

  useEffect(() => {
    if (!backend || capabilitiesCache.has(backend)) return;
    const controller = new AbortController();
    voidCall(
      (async () => {
        try {
          const res = await API.getTextModelCapabilities(backend, { signal: controller.signal });
          if (controller.signal.aborted) return;
          capabilitiesCache.set(backend, res);
          setAnswer({ backend, capabilities: res });
        } catch {
          return;
        }
      })(),
    );
    return () => controller.abort();
  }, [backend]);

  return {
    capabilities: cached ?? (answer?.backend === backend ? answer.capabilities : null),
  };
}
