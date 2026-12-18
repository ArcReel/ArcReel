import { useDesktopHost } from "@/desktop/host";
import { DesktopTitleBar } from "@/desktop/DesktopTitleBar";
import { useEffect } from "react";
import { Route, Switch, Redirect, useLocation } from "wouter";
import { parseAppLink } from "@/utils/app-link";
import { LoginPage } from "@/components/studio/auth/LoginPage";
import { NotFoundPage } from "@/components/studio/auth/NotFoundPage";
import { parseStudioLocation } from "@/components/studio/studio-location";
import { GlobalShell } from "@/components/studio/shared/GlobalShell";
import { StudioLobbySkeleton, StudioWorkbenchSkeleton } from "@/components/studio/shared/StudioSkeleton";
import { StudioToastOverlay } from "@/components/studio/shared/StudioToastOverlay";
import { LazyBoundary } from "@/components/shared/LazyBoundary";
import { LoadingState } from "@/components/shared/LoadingState";
import { LeaveGuardProvider } from "@/components/shared/edit-unit/LeaveGuard";
import { useTrackReturnTo } from "@/components/studio/shared/return-to";
import { useAuthStore } from "@/stores/auth-store";
import { useConfigStatusStore } from "@/stores/config-status-store";
import { useStudioGlassScope } from "@/studio-glass";
import { lazyNamed } from "@/utils/lazy-component";
import {
  ROUTE_APP,
  ROUTE_APP_ASSETS,
  ROUTE_APP_PROJECTS,
  ROUTE_APP_SETTINGS,
  ROUTE_APP_STUDIO,
} from "@/app-routes";

const SystemSettingsLayout = lazyNamed(() => import("@/components/studio/system-settings/SystemSettingsLayout"), "SystemSettingsLayout");
const StudioLobby = lazyNamed(() => import("@/components/studio/StudioLobby"), "StudioLobby");
const StudioWorkbench = lazyNamed(() => import("@/components/studio/StudioWorkbench"), "StudioWorkbench");
const AssetLibraryPage = lazyNamed(() => import("@/components/studio/library/AssetLibraryPage"), "AssetLibraryPage");
const OnboardingTour = lazyNamed(() => import("@/onboarding/OnboardingTour"), "OnboardingTour");

function ReturnToTracker() {
  useTrackReturnTo();
  return null;
}

function ConfigStatusLoader() {
  const isAuthenticated = useAuthStore((s) => s.isAuthenticated);

  useEffect(() => {
    if (!isAuthenticated) return;
    let cancelled = false;
    let attempts = 0;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const tick = async () => {
      await useConfigStatusStore.getState().fetch();
      if (cancelled) return;
      if (!useConfigStatusStore.getState().initialized && attempts < 5) {
        attempts += 1;
        timer = setTimeout(() => void tick(), 800 * attempts);
      }
    };
    void tick();
    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
  }, [isAuthenticated]);

  return null;
}

function RouteLoading({ initializing = false }: { initializing?: boolean }) {
  const [pathname] = useLocation();
  if (pathname === ROUTE_APP_STUDIO || pathname === ROUTE_APP_STUDIO + "/") return <StudioLobbySkeleton />;
  if (pathname === ROUTE_APP_ASSETS || pathname === ROUTE_APP_ASSETS + "/") return <StudioLobbySkeleton assets />;
  if (pathname === ROUTE_APP_SETTINGS || pathname === ROUTE_APP_SETTINGS + "/") return <StudioLobbySkeleton settings />;
  const location = parseStudioLocation(pathname, window.location.search);
  if (location) return <StudioWorkbenchSkeleton location={location} />;
  return initializing ? null : <LoadingState variant="screen" />;
}

function AuthGuard({ children }: { children: React.ReactNode }) {
  const { isAuthenticated, isLoading } = useAuthStore();

  if (isLoading) {
    return <RouteLoading />;
  }

  if (!isAuthenticated) {
    const from = window.location.pathname + window.location.search + window.location.hash;
    return <Redirect to={`/login?from=${encodeURIComponent(from)}`} replace />;
  }

  return <>{children}</>;
}

function LegacyProjectRedirect() {
  const { href, origin } = window.location;
  return <Redirect to={parseAppLink(href, origin) ?? ROUTE_APP_STUDIO} replace />;
}

export function AppRoutes({ initializing = false }: { initializing?: boolean }) {
  useStudioGlassScope();
  const desktop = useDesktopHost();
  const content = initializing ? <RouteLoading initializing /> : (
    <LeaveGuardProvider>
      <ConfigStatusLoader />
      <ReturnToTracker />
      <LazyBoundary variant="none">
        <OnboardingTour />
      </LazyBoundary>
      <LazyBoundary variant="screen" fallback={<RouteLoading />}>
        <Switch>
          <Route path="/login" component={LoginPage} />

          <Route path="/">
            <Redirect to={ROUTE_APP_STUDIO} replace />
          </Route>
          <Route path={ROUTE_APP}>
            <Redirect to={ROUTE_APP_STUDIO} replace />
          </Route>
          <Route path={`${ROUTE_APP_PROJECTS}/*?`} component={LegacyProjectRedirect} />

          <Route path={/^\/app\/(?:studio|assets|settings)\/?$/}>
            <AuthGuard>
              <GlobalShell>
                <Switch>
                  <Route path={ROUTE_APP_SETTINGS} component={SystemSettingsLayout} />
                  <Route path={ROUTE_APP_ASSETS} component={AssetLibraryPage} />
                  <Route path={ROUTE_APP_STUDIO} component={StudioLobby} />
                </Switch>
              </GlobalShell>
            </AuthGuard>
          </Route>

          <Route path={`${ROUTE_APP_STUDIO}/:projectName/*?`}>
            <AuthGuard>
              <StudioWorkbench />
            </AuthGuard>
          </Route>

          <Route>
            <NotFoundPage />
          </Route>
        </Switch>
      </LazyBoundary>
      <StudioToastOverlay />
    </LeaveGuardProvider>
  );
  if (!desktop?.capabilities.windowChrome) return content;
  return (
    <div className="flex h-dvh flex-col overflow-hidden">
      <DesktopTitleBar />
      <div className="min-h-0 flex-1 overflow-auto [&>.h-dvh]:h-full [&>.min-h-dvh]:min-h-full">
        {content}
      </div>
    </div>
  );
}
