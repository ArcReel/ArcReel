import { useGlobalShellClass } from "@/desktop/host";
import { useEffect, type ReactNode } from "react";
import { useLocation } from "wouter";
import { ROUTE_APP_ASSETS, ROUTE_APP_SETTINGS } from "@/app-routes";
import { LazyBoundary } from "@/components/shared/LazyBoundary";
import { LibraryPage, StudioLobby } from "@/route-chunks";
import { preloadOnIdle } from "@/utils/lazy-component";
import { useIsMobile } from "@/hooks/useIsMobile";
import { GlobalNav, GlobalTopBar } from "./GlobalTopBar";
import { GlobalBodySkeleton } from "./StudioSkeleton";

export function GlobalShell({ children }: { children: ReactNode }) {
  useEffect(() => preloadOnIdle(() => {
    StudioLobby.preload();
    LibraryPage.preload();
  }), []);
  const mobile = useIsMobile();
  const [path] = useLocation();
  const current = path.replace(/\/$/, "");
  return (
    <div className={`${useGlobalShellClass()} max-md:pt-[calc(var(--safe-top)+0.5rem)]`}>
      <GlobalTopBar mobile={mobile} current={current} />
      <LazyBoundary variant="pane" fallback={
        <GlobalBodySkeleton assets={current === ROUTE_APP_ASSETS} settings={current === ROUTE_APP_SETTINGS} />
      }>
        {children}
      </LazyBoundary>
      {mobile && (
        <div className="shrink-0 pb-safe">
          <GlobalNav current={current} mobile />
        </div>
      )}
    </div>
  );
}
