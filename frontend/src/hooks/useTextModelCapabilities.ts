import { useEffect, useMemo, useState } from "react";
import { API } from "@/api";
import type { TextModelCapabilitiesResponse } from "@/types";
import { voidCall } from "@/utils/async";

interface CapabilityLookup {
  request: { backend: string; attempt: number };
  capabilities: TextModelCapabilitiesResponse | null;
  error: Error | null;
}

export function useTextModelCapabilities(backend: string) {
  const [attempt, setAttempt] = useState(0);
  const [answer, setAnswer] = useState<CapabilityLookup | null>(null);

  const request = useMemo(() => ({ backend, attempt }), [backend, attempt]);
  useEffect(() => {
    if (!request.backend) return;
    const controller = new AbortController();
    const { signal } = controller;
    voidCall(
      API.getTextModelCapabilities(request.backend, { signal }).then((capabilities) => {
        if (!signal.aborted) setAnswer({ request, capabilities, error: null });
      }),
      (error) => {
        if (signal.aborted || (error instanceof Error && error.name === "AbortError")) return;
        setAnswer({
          request,
          capabilities: null,
          error: error instanceof Error ? error : new Error(String(error)),
        });
      },
    );
    return () => controller.abort();
  }, [request]);

  const current = answer?.request === request ? answer : null;
  return {
    capabilities: current?.capabilities ?? null,
    error: current?.error ?? null,
    retry: () => setAttempt((previous) => previous + 1),
  };
}
