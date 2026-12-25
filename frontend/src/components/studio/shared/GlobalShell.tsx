import { useGlobalShellClass } from "@/desktop/host";
import { useEffect, type ReactNode } from "react";
import { useLocation } from "wouter";
import { ROUTE_APP_ASSETS, ROUTE_APP_SETTINGS } from "@/app-routes";
import { LazyBoundary } from "@/components/shared/LazyBoundary";
import { LibraryPage, StudioLobby } from "@/route-chunks";
import { preloadOnIdle } from "@/utils/lazy-component";
import { GlobalTopBar } from "./GlobalTopBar";
import { GlobalBodySkeleton } from "./StudioSkeleton";

export function GlobalShell({ children }: { children: ReactNode }) {
  useEffect(() => preloadOnIdle(() => {
    StudioLobby.preload();
    LibraryPage.preload();
  }), []);
  const [path] = useLocation();
  const current = path.replace(/\/$/, "");
  return (
    <div className={useGlobalShellClass()}>
      <GlobalTopBar />
      <LazyBoundary variant="pane" fallback={
        <GlobalBodySkeleton assets={current === ROUTE_APP_ASSETS} settings={current === ROUTE_APP_SETTINGS} />
      }>
        {children}
      </LazyBoundary>
    </div>
  );
}
