import { useCallback, useState, useSyncExternalStore } from "react";

export const MOBILE_BREAKPOINT_PX = 768;

export function useIsMobile(): boolean {
  const [query] = useState(() => typeof window === "undefined"
    ? undefined
    : window.matchMedia?.(`(max-width: ${MOBILE_BREAKPOINT_PX - 1}px)`));

  const subscribe = useCallback((onChange: () => void) => {
    query?.addEventListener("change", onChange);
    return () => query?.removeEventListener("change", onChange);
  }, [query]);

  return useSyncExternalStore(subscribe, () => query?.matches ?? false, () => false);
}
