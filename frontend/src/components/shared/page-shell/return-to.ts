import { useCallback, useEffect } from "react";
import { useLocation, useRouter } from "wouter";
import { ROUTE_APP_STUDIO } from "@/app-routes";
import { parseStudioLocation } from "@/components/studio/studio-location";
import { parseAppLink } from "@/utils/app-link";
import { safeSessionStorageGet, safeSessionStorageRemove, safeSessionStorageSet } from "@/utils/storage";

const RETURN_TO_KEY = "arcreel:returnTo";
let unsavedReturnTo: string | null = null;

/** 全局设置与资产库之间往返时，保留进入之前的工作台位置。 */
export function useTrackReturnTo() {
  const [location] = useLocation();
  const router = useRouter();
  const useRawSearch = router.searchHook;
  const search = useRawSearch(router);
  useEffect(() => {
    if (location !== ROUTE_APP_STUDIO && !parseStudioLocation(location, search)) return;
    const target = window.location.pathname + window.location.search + window.location.hash;
    unsavedReturnTo = safeSessionStorageSet(RETURN_TO_KEY, target) ? null : target;
    if (unsavedReturnTo) safeSessionStorageRemove(RETURN_TO_KEY);
  }, [location, search]);
}

export function useReturnTo() {
  const [, navigate] = useLocation();
  return useCallback(() => navigate(readSettingsReturnSource().target), [navigate]);
}

export type SettingsReturnSource =
  | { kind: "project"; project: string; target: string; lobby: string }
  | { kind: "lobby"; target: string };

export function readSettingsReturnSource(): SettingsReturnSource {
  const saved = unsavedReturnTo ?? safeSessionStorageGet(RETURN_TO_KEY);
  const target = saved && parseAppLink(saved, window.location.origin);
  if (target) {
    const url = new URL(target, window.location.origin);
    const location = parseStudioLocation(url.pathname, url.search);
    if (location) return { kind: "project", project: location.project, target, lobby: ROUTE_APP_STUDIO };
  }
  return { kind: "lobby", target: ROUTE_APP_STUDIO };
}
