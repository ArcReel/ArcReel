import { useLayoutEffect, useRef, useState } from "react";
import { episodeDisplayName } from "@/utils/episode-display";
import { useTranslation } from "react-i18next";
import { Link, useLocation } from "wouter";
import {
  AlertCircle,
  BookOpen,
  Clapperboard,
  Compass,
  Shapes,
  Library,
  ChevronLeft,
  ChevronRight,
  Hand,
  Loader2,
  MoreHorizontal,
  PanelLeftClose,
  PanelLeftOpen,
  PauseCircle,
  Plus,
  Settings2,
  Trash2,
  X,
} from "lucide-react";
import { cn } from "cn";
import { ROUTE_APP_STUDIO } from "@/app-routes";
import { MobileSheet } from "./mobile/MobileSheet";
import { StudioDeleteSessionDialog } from "./agent/StudioDeleteSessionDialog";
import { Button, buttonVariants } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { BrandOrb } from "@/components/ui/orb";
import { EpisodeActions, NewEpisode } from "./EpisodeActions";
import { warmAgentPanel, warmProjectSettings, warmStudioStage, warmStudioView } from "./studio-stage-chunks";
import { AccountRow } from "./shared/AccountRow";
import { TaskCenterPopover } from "./shared/TaskCenterPopover";
import { useAssistantStore } from "@/stores/assistant-store";
import { projectsApi } from "@/api/projects";
import { API_BASE } from "@/api/transport";
import { useProjectsStore } from "@/stores/projects-store";
import { formatRelativeTime } from "@/utils/date-format";
import { useNowTick } from "@/hooks/useNowTick";
import { sessionActivity, type SessionMeta, type SessionStatus } from "@/types/agent/assistant";
import { NEW_SESSION } from "./agent/useStudioSessionRoute";
import { assetProgress } from "./assets/model/gallery-model";
import { useStudio, useStudioAgent, useStudioProject } from "./studio-context";
import { studioProjectPath, switchEpisode } from "./studio-location";
import { useStudioStore } from "./studio-store";
import { MILESTONES, milestoneFacts } from "@/onboarding/milestones";
import { useConfigStatusStore } from "@/stores/config-status-store";
import { useOnboardingStore } from "@/stores/onboarding-store";

const NO_EPISODES: never[] = [];

type SessionState = SessionStatus | "attention";

/** 行状态：等你确认（审批或提问）优先于运行状态，面板关闭时也能从侧栏读到。 */
function sessionState(session: SessionMeta): SessionState {
  const activity = sessionActivity(session);
  if (activity === "waiting") return "attention";
  if (activity === "running") return "running";
  if (session.last_outcome !== undefined) return session.last_outcome ?? "idle";
  return session.status === "running" ? "idle" : session.status;
}

function SessionStateIcon({ state, className }: { state: SessionState; className?: string }) {
  const base = cn("size-3.5 shrink-0", className);
  if (state === "attention") return <Hand aria-hidden className={cn(base, "text-warn")} />;
  if (state === "running") return <Loader2 aria-hidden className={cn(base, "animate-spin text-primary")} />;
  if (state === "error") return <AlertCircle aria-hidden className={cn(base, "text-destructive")} />;
  if (state === "interrupted") return <PauseCircle aria-hidden className={cn(base, "text-warn")} />;
  return <span aria-hidden className={cn(base, "grid place-items-center")}>
    <span className={cn("size-2 rounded-full", state === "completed" ? "bg-good" : "border border-(--sg-idle)")} />
  </span>;
}

const BADGE_CLASS: Record<SessionState, string> = {
  attention: "grid size-3.5 place-items-center bg-warn text-(--sg-island)",
  error: "size-2.5 bg-destructive",
  running: "size-2.5 bg-primary",
  completed: "size-2 bg-good",
  interrupted: "size-2 bg-warn/80",
  idle: "size-2 border border-(--sg-idle) bg-(--sg-island)",
};

function SessionOrb({ state }: { state: SessionState }) {
  return (
    <span aria-hidden className="relative inline-flex">
      <BrandOrb size="sm" busy={state === "running"} />
      <span className={cn("absolute -right-0.5 -bottom-0.5 rounded-full ring-2 ring-(--sg-island)", BADGE_CLASS[state])}>
        {state === "attention" && <Hand className="size-2" strokeWidth={3} />}
      </span>
    </span>
  );
}

const AGGREGATE_ORDER: SessionState[] = ["attention", "error", "running"];

/** 组头只汇总其余会话：等你确认优先，其次出错、运行中。 */
function aggregateState(sessions: SessionMeta[], openId: string | null): SessionState | null {
  const states = new Set(sessions.filter((s) => s.id !== openId).map(sessionState));
  return AGGREGATE_ORDER.find((state) => states.has(state)) ?? null;
}

function rowClass(current: boolean, rail: boolean) {
  return cn(
    "sg-press flex w-full min-w-0 items-center gap-2 rounded-xl text-left text-[.93rem] transition-transform duration-150 outline-none",
    "hover:bg-muted focus-visible:ring-3 focus-visible:ring-ring/50",
    rail ? "h-9 justify-center px-0" : "min-h-9 px-2 py-1.5",
    current && "bg-primary/12 text-foreground",
  );
}

export function StudioSidebar() {
  const { t } = useTranslation("dashboard");
  const { location, layout, go, openFocus } = useStudio();
  const [, navigate] = useLocation();
  const rail = layout.sidebar === "rail";
  const sheet = layout.sidebar === "sheet";
  const sidebarOpen = useStudioStore(s => s.mobileOverlay === "sidebar");
  const setOverlay = useStudioStore(s => s.setMobileOverlay);
  const project = useStudioProject();
  const setPreference = useStudioStore((s) => s.setSidebarPreference);
  const title = project?.title || location.project;
  const thumbnail = useProjectsStore((s) => s.projects.find((item) => item.name === location.project)?.thumbnail);
  const cover = thumbnail?.startsWith(`${API_BASE}/files/`)
    ? `${thumbnail}${thumbnail.includes("?") ? "&" : "?"}w=160`
    : thumbnail || (project?.style_image && projectsApi.getFileUrl(location.project, project.style_image, null, { width: 160 }));
  const [failedCover, setFailedCover] = useState<string | null>(null);
  const ratio = project?.aspect_ratio;
  const mode = project?.content_mode === "drama" ? "drama_animation" : project?.content_mode === "ad" ? "ad_short_video" : "narration_visuals";
  const { label: badge } = assetProgress(project);
  const settingsLabel = location.view === "settings" ? t("studio_back_to_workbench") : t("studio_project_settings");

  const sidebar = (
    <nav
      aria-label={t("studio_sidebar_label")}
      data-testid="studio-sidebar"
      className={cn(
        "surface-island flex min-h-0 min-w-0 flex-col overflow-hidden",
        rail ? "px-[6px] py-1.5" : "p-2",
        // 浏览器在最近的滚动容器上判定触控方向，分集和会话列表都要给抽屉保留横向手势。
        sheet && "flex-1 touch-pan-y overflow-y-auto [&_.overflow-y-auto]:touch-pan-y [&_button]:min-h-10 [&_button[data-size=icon-xs]]:min-w-10",
      )}
    >
      <div
        data-sidebar-inner=""
        className={cn("flex flex-1 shrink-0 flex-col gap-1", sheet ? "min-h-[42rem]" : "min-h-0")}
        style={rail ? { width: layout.sidebarPx - 12 } : undefined}
      >
        <div className={cn("flex shrink-0 items-center gap-1", rail ? "flex-col" : "px-0.5 pt-0.5")}>
          <Link
            href={ROUTE_APP_STUDIO}
            aria-label={t("studio_back_to_projects")}
            title={t("studio_back_to_projects")}
            className={
              rail
                ? buttonVariants({ variant: "ghost", size: "icon-sm", className: "text-muted-foreground hover:text-foreground" })
                : "sg-press mr-auto inline-flex h-7 items-center gap-1 rounded-lg px-1.5 text-xs font-medium leading-none text-muted-foreground transition-[background-color,color,transform] duration-150 outline-none hover:bg-muted hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring"
            }
          >
            <ChevronLeft aria-hidden className={rail ? "size-4" : "size-3.5 shrink-0"} />
            {!rail && <span className="leading-none">{t("studio_lobby_title")}</span>}
          </Link>
          {sheet ? (
            <Button variant="ghost" size="icon" className="size-10" aria-label={t("studio_sidebar_collapse")}
              onClick={() => setOverlay("none")}><X aria-hidden /></Button>
          ) : <Button
            variant="ghost"
            size="icon-sm"
            aria-label={rail ? t("studio_sidebar_expand") : t("studio_sidebar_collapse")}
            title={rail ? t("studio_sidebar_expand") : t("studio_sidebar_collapse")}
            disabled={rail && !layout.canExpandSidebar}
            className="text-muted-foreground hover:text-foreground disabled:pointer-events-auto disabled:cursor-not-allowed"
            onClick={() => setPreference(rail ? "full" : "rail")}
          >
            {rail ? <PanelLeftOpen aria-hidden className="size-4" /> : <PanelLeftClose aria-hidden className="size-4" />}
          </Button>}
        </div>

        <div title={title} className={cn("sd-proj mb-1 flex shrink-0 items-center gap-2.5 rounded-2xl", rail ? "justify-center" : "bg-muted p-2")}>
          {cover && failedCover !== cover ? <img src={cover} alt="" onError={() => setFailedCover(cover)}
            className="size-[2.714rem] shrink-0 rounded-xl object-cover" /> :
            <span aria-hidden className="grid size-[2.714rem] shrink-0 place-items-center rounded-xl bg-linear-to-br from-primary/25 to-primary/5 text-lg font-semibold text-primary">
              {rail ? <Clapperboard aria-hidden className="size-4" /> : Array.from(title)[0]}
            </span>}
          {!rail && <div className="min-w-0">
            <h1 className="truncate font-semibold">{title}</h1>
            <p className="truncate text-xs text-muted-foreground">{[project && t(mode), typeof ratio === "string" ? ratio : ratio?.video ?? ratio?.storyboard].filter(Boolean).join(" · ")}</p>
          </div>}
        </div>
        {(["source", "assets", "materials"] as const).map(view => {
          if (view === "source" && project?.content_mode === "ad") return null;
          const label = t(`studio_${view}`);
          const Icon = view === "source" ? BookOpen : view === "materials" ? Library : Shapes;
          return <button key={view} type="button" className={rowClass(location.view === view, rail)}
            aria-label={label} aria-current={location.view === view ? "page" : undefined} data-stage={view}
            title={rail ? label + (view === "assets" ? " · " + badge : "") : undefined}
            onPointerEnter={() => warmStudioView(view)}
            onFocus={() => warmStudioView(view)}
            onClick={() => go({ ...location, view, episode: null, selection: null })}>
            <Icon className="size-4 shrink-0" />
            {!rail && <><span className="flex-1 truncate">{label}</span>
              {view === "assets" && <span className="rounded-md bg-muted px-1.5 text-xs text-muted-foreground tabular-nums">{badge}</span>}</>}
          </button>;
        })}
        {project?.content_mode === "ad" ? (
          <div className="min-h-0 flex-1">
            {location.view === "assets" && project.episodes[0] && <button type="button" className={rowClass(false, rail)}
              aria-label={t("studio_back_to_workbench")} title={t("studio_back_to_workbench")}
              onClick={() => go(switchEpisode(location, project.episodes[0].episode))}>
              <Clapperboard className="size-4" />{!rail && t("studio_back_to_workbench")}
            </button>}
          </div>
        ) : <EpisodeSection rail={rail} />}
        <SessionSection rail={rail} />

        <div className="flex shrink-0 flex-col gap-0.5 border-t border-border pt-1">
          <OnboardingSidebarRow rail={rail} />
          <TaskCenterPopover project={location.project} rail={rail} openFocus={openFocus} />
          <button
            type="button"
            aria-label={settingsLabel}
            onPointerEnter={warmProjectSettings}
            onFocus={warmProjectSettings}
            title={rail ? settingsLabel : undefined}
            className={rowClass(location.view === "settings", rail)}
            onClick={() => {
              if (location.view === "settings") {
                if (sheet) setOverlay("none");
                navigate(useStudioStore.getState().lastWorkbenchHref ?? studioProjectPath(location.project));
              } else {
                go({ ...location, view: "settings", settingsTab: null });
              }
            }}
          >
            {location.view === "settings" ? <ChevronLeft aria-hidden className="size-4" /> : <Settings2 aria-hidden className="size-4" />}
            {rail ? null : <span className="truncate">{settingsLabel}</span>}
          </button>
          <AccountRow rail={rail} />
        </div>
      </div>
    </nav>
  );
  if (!sheet) return sidebar;
  return (
    <MobileSheet side="left" open={sidebarOpen && location.session === null}
      onOpenChange={open => setOverlay(open ? "sidebar" : "none")}
      aria-label={t("studio_sidebar_label")} data-testid="studio-sidebar-sheet">
      {sidebar}
    </MobileSheet>
  );
}

function EpisodeSection({ rail }: { rail: boolean }) {
  const { t } = useTranslation("dashboard");
  const { location, go } = useStudio();
  const episodes = useStudioProject()?.episodes ?? NO_EPISODES;
  const listRef = useRef<HTMLDivElement>(null);
  const current = location.view === "workbench" ? location.episode : null;

  // 切集或会话区、窗口改变列表高度时，只滚动分集列表。行的 offsetTop 已相对列表。
  useLayoutEffect(() => {
    const list = listRef.current;
    const row = list?.querySelector<HTMLElement>('[aria-current="true"]');
    if (!list || !row) return;
    const centerCurrent = () => {
      list.scrollTop = Math.max(0, row.offsetTop - (list.clientHeight - row.offsetHeight) / 2);
    };
    centerCurrent();
    const observer = new ResizeObserver(centerCurrent);
    observer.observe(list);
    return () => observer.disconnect();
  }, [current, rail, episodes.length]);

  return (
    <section aria-label={rail ? t("studio_episodes") : undefined} aria-labelledby={rail ? undefined : "studio-episodes-heading"} className="flex min-h-0 flex-1 flex-col gap-0.5 max-md:min-h-28">
      {!rail && <div className="flex items-center justify-between">
        <h2 id="studio-episodes-heading" className="shrink-0 px-2 pt-1 text-xs font-medium text-muted-foreground">
          {t("studio_episodes")} · {episodes.length}
        </h2>
        <NewEpisode />
      </div>}
      <div ref={listRef} data-testid="studio-episode-list" className={cn("relative flex min-h-0 flex-1 flex-col gap-0.5 overflow-y-auto", rail && "[scrollbar-width:none]")}>
        {episodes.length === 0 && !rail ? (
          <div className="px-2 py-1.5 text-sm">
            <p className="font-medium">{t("studio_episode_empty_title")}</p>
          </div>
        ) : null}
        {episodes.map((episode, index) => {
          const isCurrent = episode.episode === current;
          const name = episodeDisplayName(episodes, episode.episode, t);
          const label = episodeDisplayName(episodes, episode.episode, t, true);
          return (
            <div key={episode.episode} className="group flex shrink-0 items-center">
              <button
                data-episode={episode.episode}
                type="button"
                aria-current={isCurrent ? "true" : undefined}
                aria-label={label}
                title={rail ? label : undefined}
                className={cn(rowClass(isCurrent, rail), "flex-1")}
                onPointerEnter={() => warmStudioStage(location.stage)}
                onFocus={() => warmStudioStage(location.stage)}
                onClick={() => go(switchEpisode(location, episode.episode))}
              >
                <span
                  className={cn(
                    "grid h-6 min-w-6 shrink-0 place-items-center rounded-md px-1 text-xs font-semibold tabular-nums",
                    isCurrent ? "bg-primary text-primary-foreground" : "bg-muted text-muted-foreground",
                  )}
                >
                  {index + 1}
                </span>
                {rail ? null : (
                  <span className="min-w-0 flex-1">
                    <span className="block truncate font-medium">{name}</span>
                    <span className="block truncate text-xs text-muted-foreground">
                      {episode.item_count ? t("studio_shots_count", { count: episode.item_count }) : t("studio_script_draft")}
                    </span>
                  </span>
                )}
              </button>
              {!rail && <EpisodeActions episodes={episodes} index={index} />}
            </div>
          );
        })}
      </div>
    </section>
  );
}

function SessionSection({ rail }: { rail: boolean }) {
  const { t } = useTranslation("dashboard");
  const { location, openSession } = useStudio();
  const { deleteSession } = useStudioAgent();
  const sessions = useAssistantStore((s) => s.sessions);
  const draftOpen = useAssistantStore((s) => s.isDraftSession && s.currentSessionId === null);
  const collapsed = useStudioStore((s) => !rail && s.sessionsCollapsed);
  const setCollapsed = useStudioStore((s) => s.setSessionsCollapsed);
  const [toDelete, setToDelete] = useState<SessionMeta | null>(null);
  const aggregate = rail ? null : aggregateState(sessions, location.session);
  const stateLabel = (state: SessionState) => t(`studio_session_status_${state}`);
  // 已经开着一个空白新会话时，新建按钮只是把它带到前面，不再叠一份。
  const newOpen = location.session === NEW_SESSION && draftOpen;

  return (
    <section
      data-testid="studio-sessions"
      data-state={collapsed ? "collapsed" : "expanded"}
      className={cn("flex shrink-0 flex-col gap-0.5 border-t border-border pt-1", !collapsed && "max-h-[40%] min-h-0 max-md:shrink")}
    >
      <div className={cn("flex shrink-0 items-center gap-0.5", rail && "justify-center")}>
        {!rail && (
          <button
            type="button"
            aria-expanded={!collapsed}
            aria-controls="studio-session-list"
            onClick={() => setCollapsed(!collapsed)}
            aria-label={aggregate ? `${t("studio_sessions")} · ${stateLabel(aggregate)}` : t("studio_sessions")}
            className={cn(rowClass(false, false), "flex-1")}
          >
            <ChevronRight aria-hidden className={cn("size-3.5 transition-transform", !collapsed && "rotate-90")} />
            <span className="min-w-0 flex-1 truncate text-left text-xs font-medium text-muted-foreground">
              {t("studio_sessions")}
            </span>
            {sessions.length > 0 ? <span className="text-xs text-muted-foreground tabular-nums">{sessions.length}</span> : null}
            {aggregate && <SessionStateIcon state={aggregate} />}
          </button>
        )}
        <Button
          variant="ghost"
          size="icon-sm"
          className={rail ? "size-[36px] rounded-full aria-pressed:bg-primary/12" : undefined}
          id="studio-session-new"
          data-testid="studio-session-new"
          aria-label={t("studio_session_new")}
          title={t("studio_session_new")}
          aria-pressed={newOpen}
          onPointerEnter={warmAgentPanel}
          onFocus={warmAgentPanel}
          onClick={() => openSession(NEW_SESSION)}
        >
          {rail && !sessions.length ? <BrandOrb size="sm" /> : <Plus aria-hidden />}
        </Button>
      </div>
      {collapsed || (rail && !sessions.length) ? null : (
        <div id="studio-session-list" className={cn("relative flex min-h-0 flex-col gap-0.5 overflow-y-auto", rail && "py-1 [scrollbar-width:none]")}>
          {sessions.length === 0 && !rail ? (
            <p className="px-2 py-1 text-xs text-muted-foreground">{t("studio_sessions_empty")}</p>
          ) : null}
          {sessions.map((session) => {
            const open = session.id === location.session;
            const name = session.title || t("studio_session_untitled");
            const state = sessionState(session);
            const label = `${name} · ${stateLabel(state)}`;
            return (
              <div key={session.id} className="group/session relative flex min-w-0 shrink-0 items-center">
                <button
                  type="button"
                  data-session-id={session.id}
                  data-session-state={state}
                  aria-current={open ? "true" : undefined}
                  aria-label={label}
                  title={rail ? label : undefined}
                  className={cn(rowClass(open, rail), rail ? "mx-auto size-[36px] rounded-full" : "pr-8", rail && open && "ring-1 ring-primary/35")}
                  onPointerEnter={warmAgentPanel}
                  onFocus={warmAgentPanel}
                  onClick={() => openSession(session.id)}
                >
                  {rail ? <SessionOrb state={state} /> : (
                    <>
                      <SessionStateIcon state={state} className={open && state === "idle" ? "text-primary" : undefined} />
                      <span className="flex min-w-0 flex-1 flex-col">
                        <span className="truncate">{name}</span>
                        <span className={cn("truncate text-xs", state === "attention" ? "text-warn" : state === "error" ? "text-destructive" : "text-muted-foreground")}>
                          {stateLabel(state)}<SessionAge value={session.updated_at} />
                        </span>
                      </span>
                    </>
                  )}
                </button>
                {rail ? null : (
                  <span className="absolute right-1 [@media(hover:hover)_and_(pointer:fine)]:opacity-0 group-hover/session:opacity-100 has-focus-visible:opacity-100 has-aria-expanded:opacity-100">
                  <DropdownMenu>
                    <DropdownMenuTrigger
                      render={
                        <Button
                          variant="ghost"
                          size="icon-xs"
                          className="max-md:size-10"
                          aria-label={t("studio_session_menu", { name })}
                        />
                      }
                    >
                      <MoreHorizontal aria-hidden />
                    </DropdownMenuTrigger>
                    <DropdownMenuContent side="right" align="start" data-testid="studio-session-menu">
                      <DropdownMenuItem variant="destructive" onClick={() => setToDelete(session)}>
                        <Trash2 aria-hidden />
                        {t("delete_session")}
                      </DropdownMenuItem>
                    </DropdownMenuContent>
                  </DropdownMenu>
                  </span>
                )}
              </div>
            );
          })}
        </div>
      )}
      <StudioDeleteSessionDialog session={toDelete} onDelete={deleteSession} onClose={() => setToDelete(null)} />
    </section>
  );
}

function OnboardingSidebarRow({ rail }: { rail: boolean }) {
  const { t } = useTranslation("onboarding");
  const seen = useOnboardingStore((s) => s.seen);
  const active = useOnboardingStore((s) => s.active);
  const progress = useOnboardingStore((s) => s.progress);
  const openChecklist = useOnboardingStore((s) => s.openChecklist);
  const media = useConfigStatusStore((s) => s.availableMediaTypes);
  const agentReady = useConfigStatusStore((s) => s.isEmbeddedAgentConfigured);
  if (!(active || seen === false)) return null;
  const facts = milestoneFacts(media, agentReady, progress);
  const done = MILESTONES.filter((id) => facts[id]).length;
  const allDone = done === MILESTONES.length;
  const label = allDone ? t("checklist_complete_launcher") : t("checklist_launcher");
  const count = `${done}/${MILESTONES.length}`;
  return (
    <button
      type="button"
      data-testid="studio-onboarding-launcher"
      aria-label={`${label} ${count}`}
      title={rail ? `${label} · ${count}` : undefined}
      className={cn(rowClass(false, rail), "text-primary hover:text-primary")}
      onClick={openChecklist}
    >
      <Compass aria-hidden className="size-4 shrink-0" />
      {rail ? null : (
        <>
          <span className="min-w-0 flex-1 truncate font-medium">{label}</span>
          <span className="rounded-full bg-primary/12 px-1.5 py-0.5 text-xs font-medium text-primary tabular-nums">{count}</span>
        </>
      )}
    </button>
  );
}

function SessionAge({ value }: { value: string }) {
  const { i18n } = useTranslation();
  const age = formatRelativeTime(value, i18n.language, useNowTick());
  return age ? <time dateTime={value}> · {age}</time> : null;
}
