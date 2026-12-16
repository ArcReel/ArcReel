import type { ReactNode } from "react";
import { useLocation } from "wouter";
import { ROUTE_APP_ASSETS } from "@/app-routes";
import { LazyBoundary } from "@/components/shared/LazyBoundary";
import { GlobalTopBar } from "./GlobalTopBar";
import { GlobalBodySkeleton } from "./StudioSkeleton";

export function GlobalShell({ children }: { children: ReactNode }) {
  const [path] = useLocation();
  const assets = path.replace(/\/$/, "") === ROUTE_APP_ASSETS;
  return (
    <div className="surface-canvas flex h-dvh flex-col gap-2 overflow-hidden p-2">
      <GlobalTopBar />
      <LazyBoundary variant="none" fallback={<GlobalBodySkeleton assets={assets} />}>
        {children}
      </LazyBoundary>
    </div>
  );
}
