import { useWindowChrome } from "@/desktop/host";
import { Suspense, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import { Redirect, useLocation, useRouter } from "wouter";
import { useHistoryState } from "wouter/use-browser-location";
import { useConfirmLeave } from "@/components/shared/edit-unit/LeaveGuard";
import { useTaskFailureNotifications } from "@/hooks/useTaskFailureNotifications";
import { NotFoundPage } from "@/not-found-chunk";
import { useProjectEventsSSE } from "@/hooks/useProjectEventsSSE";
import { useTaskRefresh } from "@/hooks/useTaskRefresh";
import { useWorkspaceProjection } from "@/hooks/useWorkspaceProjection";
import { useAssistantSession } from "@/hooks/useAssistantSession";
import { takeFreshProject } from "@/onboarding/fresh-project";
import { useConfigStatusStore } from "@/stores/config-status-store";
import { useProjectsStore } from "@/stores/projects-store";
import type { FocusTarget } from "@/types";
import { ColumnResize } from "./layout/ColumnResize";
import { useStudioLayout } from "./layout/useStudioLayout";
import { BrandOrb } from "@/components/ui/orb";
import { cancelAgentMorph, transitionAgentPanel } from "./agent/panel-morph";
import { useAgentPanelShortcut } from "./agent/useAgentPanelShortcut";
import { NEW_SESSION, useStudioSessionRoute } from "./agent/useStudioSessionRoute";
import { StudioAgentPanel } from "./studio-stage-chunks";
import { StudioAgentContext, StudioContext, type StudioContextValue } from "./studio-context";
import { buildStudioPath, parseStudioLocation, resolveStudioFocus, switchEpisode, type StudioLocation } from "./studio-location";
import { useStudioChanges } from "./useStudioChanges";
import { useBatchNotifications } from "./useBatchNotifications";
import { useOpenNotification } from "./useOpenNotification";
import { entryEpisode, rememberEpisode, useStudioStore } from "./studio-store";
import { MobileStudioDock } from "./mobile/MobileStudioDock";
import { StudioSidebar } from "./StudioSidebar";
import { StudioWorkArea } from "./StudioStage";
import { StudioTopBar } from "./StudioTopBar";
import { StudioPendingProvider } from "./StudioPendingItems";

/** 一次 Escape 只收起一个抽屉。焦点在外时，先收起最近打开的抽屉。 */
function useDrawerEscape(agent: boolean, inspector: boolean, closeAgent: () => void, closeInspector: () => void) {
  const latest = useRef<"agent" | "inspector">("inspector");
  useEffect(() => {
    if (agent) latest.current = "agent";
  }, [agent]);
  useEffect(() => {
    if (inspector) latest.current = "inspector";
  }, [inspector]);

  useEffect(() => {
    if (!agent && !inspector) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented) return;
      const target = event.target instanceof Element ? event.target : document.activeElement;
      const focused = target?.closest<HTMLElement>("[data-studio-drawer]")?.dataset.studioDrawer;
      event.preventDefault();
      if (agent && (!inspector || (focused ?? latest.current) === "agent")) closeAgent();
      else closeInspector();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [agent, inspector, closeAgent, closeInspector]);
}

export function StudioWorkbench() {
  const [pathname, navigate] = useLocation();
  // useSearch 会先执行 decodeURI，导致资产名里的字面量 %20 又被 URLSearchParams 解成空格。
  const router = useRouter();
  const useRawSearch = router.searchHook;
  const search = useRawSearch(router);
  const location = useMemo(() => parseStudioLocation(pathname, search), [pathname, search]);
  if (!location) return <NotFoundPage />;
  return <StudioProject key={location.project} location={location} navigate={navigate} />;
}

function StudioProject({
  location,
  navigate,
}: {
  location: StudioLocation;
  navigate: ReturnType<typeof useLocation>[1];
}) {
  const project = location.project;
  const missing = useWorkspaceProjection(project, location.view === "workbench" ? location.episode : null, location.episode === null);
  useTaskRefresh(project);
  useTaskFailureNotifications(project);
  const agent = useAssistantSession(project);

  const enterProject = useStudioStore((s) => s.enterProject);
  const previousAsset = useRef<string | null>(null);
  useLayoutEffect(() => {
    enterProject(project);
    return () => {
      previousAsset.current = null;
      enterProject(null);
    };
  }, [enterProject, project]);

  const projectData = useProjectsStore((s) => (s.currentProjectName === project ? s.currentProjectData : null));
  const landingEpisode = useMemo(() => (projectData ? entryEpisode(project, projectData.episodes) : null), [project, projectData]);
  const href = buildStudioPath(location);
  const appLinkId = useHistoryState<{ appLinkId?: number } | null>()?.appLinkId;

  const inspectorDrawerOpen = useStudioStore((s) => s.inspectorDrawerOpen);
  const layout = useStudioLayout(location, projectData, inspectorDrawerOpen);

  const mobile = layout.mode === "mobile";
  const confirmLeave = useConfirmLeave();

  const go = useCallback<StudioContextValue["go"]>(
    (next, options) => {
      const store = useStudioStore.getState();
      if (mobile && location.session === null && store.mobileOverlay === "sidebar") store.setMobileOverlay("none");
      const target = buildStudioPath(next);
      const navOptions = next.review && appLinkId !== undefined ? { ...options, state: { appLinkId } } : options;
      const shouldPushReturn =
        next.view === "materials" && (location.view === "assets" || (location.view === "workbench" && location.episode !== null));
      if (target === href) return;
      const proceed = () => {
        if (shouldPushReturn) useStudioStore.getState().pushReturnPoint(href);
        navigate(target, navOptions);
      };
      if (shouldPushReturn) confirmLeave(proceed);
      else proceed();
    },
    [appLinkId, confirmLeave, href, mobile, location.session, location.view, location.episode, navigate],
  );

  const setLastWorkbenchHref = useStudioStore((s) => s.setLastWorkbenchHref);
  useEffect(() => {
    if (location.view === "settings" || (location.view === "workbench" && !location.episode)) return;
    // 项目记忆只恢复工作位置，不能把一次审片请求存成下次返回的自动播放。
    setLastWorkbenchHref(buildStudioPath({ ...location, review: undefined, session: null, approvalId: null }));
    if (location.episode) rememberEpisode(project, location.episode);
  }, [location, project, setLastWorkbenchHref]);

  const legacyEpisode = location.legacyAssetEpisode;
  useEffect(() => {
    if (legacyEpisode) useStudioStore.getState().pushReturnPoint(buildStudioPath(switchEpisode(location, legacyEpisode)));
  }, [legacyEpisode, location]);
  const rootRedirect = legacyEpisode ? href
    : projectData && ((location.view === "workbench" && location.episode === null) ||
        (location.view === "source" && projectData.content_mode === "ad"))
      ? buildStudioPath({ ...location, episode: landingEpisode,
          view: landingEpisode ? "workbench" : projectData.content_mode === "ad" ? "assets" : "source" })
      : null;

  const returnStack = useStudioStore((s) => s.returnStack);
  useLayoutEffect(() => {
    const store = useStudioStore.getState();
    if (store.pendingShotHref && store.pendingShotHref !== href) store.setPendingShotHref(null);
  }, [href]);

  const openFocus = useCallback(
    (target: FocusTarget, stage?: StudioLocation["stage"]) => {
      const next = resolveStudioFocus(target, location);
      if (mobile && target.kind !== "session" && target.kind !== "approval") {
        next.session = null;
        next.approvalId = null;
      }
      if (stage && target.kind === "episode") next.stage = stage;
      const nextHref = buildStudioPath(next);
      const store = useStudioStore.getState();
      const shotHref = target.kind === "shot" ? nextHref : null;
      if (nextHref === href) {
        store.setPendingShotHref(shotHref);
        return;
      }
      confirmLeave(() => {
        store.setPendingShotHref(shotHref);
        store.pushReturnPoint(href);
        go(next);
      }, { to: nextHref });
    },
    [confirmLeave, go, href, location, mobile],
  );
  const openNotification = useOpenNotification(location, openFocus);
  const markChanges = useStudioChanges(location);
  const terminal = useBatchNotifications(project, openNotification, markChanges);
  useProjectEventsSSE(project, markChanges, terminal);

  const returnToOrigin = useCallback(() => confirmLeave(() => {
    const point = useStudioStore.getState().popReturnPoint();
    if (point) navigate(point.href);
  }), [confirmLeave, navigate]);
  const dismissReturn = useStudioStore((s) => s.clearReturnPoints);

  // 新选择自动打开窄屏抽屉，手动关闭时保留选择与草稿。
  const assetId = location.view === "assets" && location.selection?.kind === "asset"
    ? `${location.selection.asset_type}/${location.selection.asset_id}` : null;
  useLayoutEffect(() => {
    const store = useStudioStore.getState();
    if (assetId !== previousAsset.current) {
      store.setInspectorDrawerOpen(!!assetId && layout.inspector === "drawer");
    }
    previousAsset.current = assetId;
  }, [assetId, layout.inspector]);

  // 会话由地址控制，其他面板由 store 控制。先处理地址变化，再响应会话期间新的面板请求。
  const overlay = useStudioStore(s => s.mobileOverlay);
  useLayoutEffect(() => {
    if (mobile && location.session !== null) useStudioStore.getState().setMobileOverlay("none");
  }, [mobile, location.session]);
  useLayoutEffect(() => {
    const store = useStudioStore.getState();
    if (overlay === "none" || overlay !== store.mobileOverlay) return;
    if ((overlay === "sidebar" && !mobile) || (overlay === "bin" && layout.bin !== "sheet") ||
      (mobile && overlay === "inspector" && layout.inspector === "off")) {
      store.setMobileOverlay("none");
    } else if (mobile && location.session !== null) {
      go({ ...location, session: null, approvalId: null });
    }
  }, [go, layout.bin, layout.inspector, location, mobile, overlay]);

  useStudioSessionRoute(location, go, agent);
  // 浏览器后退、布局偏好变更或离开项目时，旧面板的终点已不再有效。
  useLayoutEffect(() => cancelAgentMorph, [layout.sidebarPx, layout.agentPx, layout.agent]);
  const openSession = useCallback(
    (session: string) => {
      const next = { ...location, session, approvalId: null };
      if (location.session !== null) go(next);
      else transitionAgentPanel("open", session, () => go(next));
    },
    [go, location],
  );
  const closeAgent = useCallback(() => {
    if (location.session === null) return;
    transitionAgentPanel("close", location.session, () => go({ ...location, session: null, approvalId: null }));
  }, [go, location]);
  useAgentPanelShortcut(location.session !== null, openSession, closeAgent);

  // 刚从新建弹窗进入的空项目：Agent 已可用时自动展开一次面板，让预填的灵感或起步提示直接可见。
  const agentKnown = useConfigStatusStore((s) => s.initialized);
  const agentReady = useConfigStatusStore((s) => s.isEmbeddedAgentConfigured);
  const sessionOpen = location.session !== null;
  useEffect(() => {
    if (sessionOpen) {
      takeFreshProject(project);
      return;
    }
    if (!projectData || !agentKnown || rootRedirect) return;
    if (!agentReady || projectData.episodes.some((episode) => (episode.item_count ?? 0) > 0)) return;
    if (!takeFreshProject(project)) return;
    openSession(NEW_SESSION);
  }, [agentKnown, agentReady, openSession, project, projectData, rootRedirect, sessionOpen]);
  const closeInspector = useCallback(() => useStudioStore.getState().setInspectorDrawerOpen(false), []);
  useDrawerEscape(!mobile && layout.agent === "drawer", !mobile && layout.inspector === "drawer" && inspectorDrawerOpen, closeAgent, closeInspector);

  const value = useMemo<StudioContextValue>(
    () => ({
      location,
      appLinkId,
      layout,
      go,
      openFocus,
      openNotification,
      canReturn: returnStack.length > 0,
      returnToOrigin,
      dismissReturn,
      openSession,
      closeAgent,
    }),
    [appLinkId, closeAgent, dismissReturn, go, layout, location, openFocus, openNotification, openSession, returnStack.length, returnToOrigin],
  );

  const chrome = useWindowChrome();
  const outer = [layout.sidebarPx, layout.agentPx].filter((w) => w > 0).map((w) => `${w}px`);
  const shellVars = {
    "--studio-gap": `${layout.gap}px`,
    "--studio-cols": [...outer, "minmax(0,1fr)"].join(" "),
  } as CSSProperties;

  const agentOpen = location.session !== null;
  const [mobileAgentMounted, setMobileAgentMounted] = useState(agentOpen);
  if (mobile && agentOpen && !mobileAgentMounted) setMobileAgentMounted(true);

  if (missing) return <NotFoundPage />;
  const agentFallback = (drawer: boolean) => (
    <aside
      aria-busy="true"
      className={
        drawer
          ? `surface-island absolute left-(--studio-drawer-left) z-sticky w-(--studio-drawer-w) ${chrome ? "top-[50px] bottom-(--studio-gap)" : "inset-y-(--studio-gap)"}`
          : "surface-island min-h-0 min-w-0"
      }
      style={
        drawer
          ? ({ "--studio-drawer-left": `${layout.sidebarPx + 2 * layout.gap}px`, "--studio-drawer-w": `${layout.agentDrawerPx}px` } as CSSProperties)
          : undefined
      }
    />
  );
  return (
    <StudioContext.Provider value={value}>
      <StudioAgentContext.Provider value={agent}>
      <StudioPendingProvider>
      {rootRedirect ? <Redirect to={rootRedirect} replace /> : null}
      <div
        data-testid="studio-shell"
        data-layout-mode={layout.mode}
        data-sidebar={layout.sidebar}
        data-agent={layout.agent}
        data-inspector={layout.inspector}
        data-inspector-docked={layout.inspectorDocked ? "true" : "false"}
        data-bin={layout.bin}
        data-steps={layout.steps.join(" ")}
        data-stage-min={layout.stageMin}
        style={shellVars}
        className={mobile
          ? "surface-canvas relative flex h-dvh w-full flex-col overflow-hidden pt-safe"
          : chrome
          ? "surface-canvas relative grid h-dvh w-full grid-cols-(--studio-cols) grid-rows-[50px_minmax(0,1fr)] gap-x-(--studio-gap) gap-y-0 overflow-hidden px-(--studio-gap) pb-(--studio-gap) pt-0"
          : "surface-canvas relative grid h-dvh w-full grid-cols-(--studio-cols) gap-(--studio-gap) overflow-hidden p-(--studio-gap)"}
      >
        {mobile ? <>
          <StudioWorkArea key="workarea" />
          <MobileStudioDock />
          <StudioSidebar />
          {mobileAgentMounted ? <Suspense fallback={null}><StudioAgentPanel drawer /></Suspense> : null}
        </> : <>
          {chrome && <StudioTopBar />}
          <StudioSidebar />
          <div hidden data-agent-echo><BrandOrb size="sm" /></div>
          {layout.agent === "pref" || layout.agent === "min" ? (
            <Suspense fallback={agentFallback(false)}><StudioAgentPanel /></Suspense>
          ) : null}
          {layout.agentPx > 0 && <ColumnResize column="agent" />}
          <StudioWorkArea key="workarea" />
          {layout.agent === "drawer" ? (
            <Suspense fallback={agentFallback(true)}><StudioAgentPanel drawer /></Suspense>
          ) : null}
        </>}
      </div>
      </StudioPendingProvider>
      </StudioAgentContext.Provider>
    </StudioContext.Provider>
  );
}
