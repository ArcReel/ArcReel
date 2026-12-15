import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, type CSSProperties } from "react";
import { Redirect, useLocation, useRouter } from "wouter";
import { useHistoryState } from "wouter/use-browser-location";
import { useConfirmLeave } from "@/components/shared/edit-unit/LeaveGuard";
import { useTaskFailureNotifications } from "@/hooks/useTaskFailureNotifications";
import { NotFoundPage } from "@/components/pages/NotFoundPage";
import { useProjectEventsSSE } from "@/hooks/useProjectEventsSSE";
import { useTaskRefresh } from "@/hooks/useTaskRefresh";
import { useWorkspaceProjection } from "@/hooks/useWorkspaceProjection";
import { useAssistantSession } from "@/hooks/useAssistantSession";
import { useProjectsStore } from "@/stores/projects-store";
import type { FocusTarget, ProjectData } from "@/types";
import type { StudioLayoutInput } from "./layout/plan-layout";
import { ColumnResize } from "./layout/ColumnResize";
import { useStudioLayout } from "./layout/useStudioLayout";
import { morphAgentPanel } from "./agent/panel-morph";
import { useAgentPanelShortcut } from "./agent/useAgentPanelShortcut";
import { useStudioSessionRoute } from "./agent/useStudioSessionRoute";
import { StudioAgentPanel } from "./StudioAgentPanel";
import { StudioAgentContext, StudioContext, type StudioContextValue } from "./studio-context";
import { buildStudioPath, parseStudioLocation, resolveStudioFocus, switchEpisode, type StudioLocation } from "./studio-location";
import { useStudioChanges } from "./useStudioChanges";
import { useBatchNotifications } from "./useBatchNotifications";
import { useOpenNotification } from "./useOpenNotification";
import { entryEpisode, rememberEpisode, useStudioStore } from "./studio-store";
import { EpisodeActionsProvider } from "./EpisodeActions";
import { StudioSidebar } from "./StudioSidebar";
import { StudioWorkArea } from "./StudioStage";

/** 当前位置需要的列：阶段声明的检查器与素材库，以及分镜阶段 16:9 画幅想要的更宽舞台。 */
function stageColumns(
  location: StudioLocation,
  aspectRatio: ProjectData["aspect_ratio"],
): Pick<StudioLayoutInput, "stage" | "inspectorKind" | "wideStage"> {
  if (location.view === "source") return { stage: "source", inspectorKind: "outline", wideStage: false };
  const stage = location.view === "workbench" ? location.stage : location.view;
  const visible = stage === "assets" ? location.selection?.kind === "asset" : stage !== "settings" && location.episode !== null;
  return {
    stage,
    inspectorKind: !visible ? "none" : stage === "script" ? "outline" : "detail",
    wideStage: stage === "shots" && (typeof aspectRatio === "string" ? aspectRatio : aspectRatio?.video ?? aspectRatio?.storyboard) === "16:9",
  };
}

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
  const agent = useAssistantSession(project, { selectSession: false });

  const enterProject = useStudioStore((s) => s.enterProject);
  useEffect(() => {
    enterProject(project);
    return () => enterProject(null);
  }, [enterProject, project]);

  const projectData = useProjectsStore((s) => (s.currentProjectName === project ? s.currentProjectData : null));
  const landingEpisode = useMemo(() => (projectData ? entryEpisode(project, projectData.episodes) : null), [project, projectData]);
  const href = buildStudioPath(location);
  const appLinkId = useHistoryState<{ appLinkId?: number } | null>()?.appLinkId;

  const go = useCallback<StudioContextValue["go"]>(
    (next, options) => {
      const target = buildStudioPath(next);
      if (target !== href) navigate(target, next.review && appLinkId !== undefined ? { ...options, state: { appLinkId } } : options);
    },
    [appLinkId, href, navigate],
  );

  const setLastWorkbenchHref = useStudioStore((s) => s.setLastWorkbenchHref);
  useEffect(() => {
    if (location.view !== "workbench" || location.episode === null) return;
    // 项目记忆只恢复工作位置，不能把一次审片请求存成下次返回的自动播放。
    setLastWorkbenchHref(buildStudioPath({ ...location, review: undefined }));
    rememberEpisode(project, location.episode);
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

  const confirmLeave = useConfirmLeave();
  const openFocus = useCallback(
    (target: FocusTarget, stage?: StudioLocation["stage"]) => {
      const next = resolveStudioFocus(target, location);
      if (stage && target.kind === "episode") next.stage = stage;
      const nextHref = buildStudioPath(next);
      const store = useStudioStore.getState();
      store.setPendingShotHref(target.kind === "shot" ? nextHref : null);
      if (nextHref === href) return;
      const follow = () => {
        store.pushReturnPoint(href);
        go(next);
      };
      if (target.kind === "asset") confirmLeave(follow);
      else follow();
    },
    [confirmLeave, go, href, location],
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

  const sidebarPreference = useStudioStore((s) => s.sidebarPreference);
  const assetDetail = location.view === "assets" && location.selection?.kind === "asset";
  const drawerOpen = useStudioStore((s) => s.inspectorDrawerOpen);
  const inspectorDrawerOpen = assetDetail || drawerOpen;
  const layout = useStudioLayout({
    ...stageColumns(location, projectData?.aspect_ratio),
    agentOpen: location.session !== null,
    sidebarPreference,
    inspectorDrawerOpen,
  });

  useStudioSessionRoute(location, go, agent);
  const openSession = useCallback(
    (session: string, origin?: HTMLElement | null) => {
      const next = { ...location, session, approvalId: null };
      if (location.session !== null) go(next);
      else morphAgentPanel(() => go(next), { from: origin });
    },
    [go, location],
  );
  const closeAgent = useCallback(() => {
    // 收回目标在提交后才确定：侧栏可能已从图标栏恢复，会话组也可能是收起的。
    const findTarget = () =>
      document.querySelector<HTMLElement>(`[data-session-id="${CSS.escape(location.session ?? "")}"]`) ??
      document.querySelector<HTMLElement>('[aria-controls="studio-session-list"]');
    morphAgentPanel(() => go({ ...location, session: null, approvalId: null }), { to: findTarget });
    findTarget()?.focus({ preventScroll: true });
  }, [go, location]);
  useAgentPanelShortcut(location.session !== null, openSession, closeAgent);
  const closeInspector = useCallback(() => {
    if (assetDetail) go({ ...location, selection: null });
    else useStudioStore.getState().setInspectorDrawerOpen(false);
  }, [assetDetail, go, location]);
  useDrawerEscape(layout.agent === "drawer", assetDetail || (layout.inspector === "drawer" && inspectorDrawerOpen), closeAgent, closeInspector);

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

  const outer = [layout.sidebarPx, layout.agentPx].filter((w) => w > 0).map((w) => `${w}px`);
  const shellVars = {
    "--studio-gap": `${layout.gap}px`,
    "--studio-cols": [...outer, "minmax(0,1fr)"].join(" "),
  } as CSSProperties;

  if (missing) return <NotFoundPage />;
  return (
    <StudioContext.Provider value={value}>
      <StudioAgentContext.Provider value={agent}>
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
        className="surface-canvas relative grid h-dvh w-full grid-cols-(--studio-cols) gap-(--studio-gap) overflow-hidden p-(--studio-gap)"
      >
        <EpisodeActionsProvider>
          <StudioSidebar />
          {layout.agent === "pref" || layout.agent === "min" ? <StudioAgentPanel /> : null}
          {layout.agentPx > 0 && <ColumnResize column="agent" />}
          <StudioWorkArea />
        </EpisodeActionsProvider>
        {layout.agent === "drawer" ? <StudioAgentPanel drawer /> : null}
      </div>
      </StudioAgentContext.Provider>
    </StudioContext.Provider>
  );
}
