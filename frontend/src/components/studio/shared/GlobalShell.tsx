import { useGlobalShellClass } from "@/desktop/host";
import type { ReactNode } from "react";
import { useLocation } from "wouter";
import { ROUTE_APP_ASSETS, ROUTE_APP_SETTINGS } from "@/app-routes";
import { LazyBoundary } from "@/components/shared/LazyBoundary";
import { GlobalTopBar } from "./GlobalTopBar";
import { GlobalBodySkeleton } from "./StudioSkeleton";

export function GlobalShell({ children }: { children: ReactNode }) {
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
