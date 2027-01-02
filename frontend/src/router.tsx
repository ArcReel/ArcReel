import { DesktopWindowBridge } from "@/desktop/DesktopWindowBridge";
import { useEffect } from "react";
import { Route, Switch, Redirect, useLocation } from "wouter";
import { parseAppLink } from "@/utils/app-link";
import { parseStudioLocation } from "@/components/studio/studio-location";
import { StudioLobbySkeleton, StudioWorkbenchSkeleton } from "@/components/studio/shared/StudioSkeleton";
import { StudioToastOverlay } from "@/components/studio/shared/StudioToastOverlay";
import { LazyBoundary } from "@/components/shared/LazyBoundary";
import { LoadingState } from "@/components/shared/LoadingState";
import { LeaveGuardProvider } from "@/components/shared/edit-unit/LeaveGuard";
import { useTrackReturnTo } from "@/components/studio/shared/return-to";
import { OnboardingTour } from "@/onboarding/OnboardingTour";
import { useAuthStore } from "@/stores/auth-store";
import { useConfigStatusStore } from "@/stores/config-status-store";
import { useStudioGlassScope } from "@/studio-glass";
import {
  LibraryPage,
  LoginPage,
  preloadGlobalRoute,
  StudioLobby,
  SystemSettingsLayout,
} from "@/route-chunks";
import { NotFoundPage } from "@/not-found-chunk";
import { StudioWorkbench } from "@/workbench-chunk";
import { warmAgentPanel, warmStudioStage, warmStudioView } from "@/components/studio/studio-stage-chunks";
import { lazyNamed } from "@/utils/lazy-component";
import {
  ROUTE_APP,
  ROUTE_APP_ASSETS,
  ROUTE_APP_PROJECTS,
  ROUTE_APP_SETTINGS,
  ROUTE_APP_STUDIO,
} from "@/app-routes";

const GlobalShell = lazyNamed(() => import("@/components/studio/shared/GlobalShell"), "GlobalShell");

export function preloadInitialRoute(pathname: string, search: string) {
  const clean = pathname.replace(/\/$/, "") || "/";
  if (clean === "/login") {
    LoginPage.preload();
    return;
  }
  const globalPath = clean === "/" || clean === ROUTE_APP ? ROUTE_APP_STUDIO : clean;
  if (globalPath === ROUTE_APP_STUDIO || globalPath === ROUTE_APP_ASSETS || globalPath === ROUTE_APP_SETTINGS) {
    GlobalShell.preload();
    preloadGlobalRoute(globalPath);
    return;
  }
  const studio = parseStudioLocation(pathname, search);
  if (studio) {
    StudioWorkbench.preload();
    if (studio.view === "workbench") {
      if (studio.episode !== null) warmStudioStage(studio.stage);
    } else {
      warmStudioView(studio.view);
    }
    if (studio.session !== null) warmAgentPanel();
  }
}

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
  const isAuthenticated = useAuthStore((s) => s.isAuthenticated);
  const isLoading = useAuthStore((s) => s.isLoading);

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
  const content = initializing ? <RouteLoading initializing /> : (
    <LeaveGuardProvider>
      <ConfigStatusLoader />
      <ReturnToTracker />
      <OnboardingTour />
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
                  <Route path={ROUTE_APP_ASSETS} component={LibraryPage} />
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
  return <><DesktopWindowBridge />{content}</>;
}
