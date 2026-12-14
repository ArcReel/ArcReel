import { useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useLocation } from "wouter";
import {
  AlertCircle,
  CircleUserRound,
  ChevronLeft,
  ChevronRight,
  CircleDot,
  Hand,
  ListChecks,
  Loader2,
  MoreHorizontal,
  PanelLeftClose,
  PanelLeftOpen,
  PauseCircle,
  Plus,
  Settings2,
  Sparkles,
  Trash2,
} from "lucide-react";
import { cn } from "cn";
import { ROUTE_APP_SETTINGS, ROUTE_APP_STUDIO } from "@/app-routes";
import { DeleteSessionDialog } from "@/components/copilot/DeleteSessionDialog";
import { Button, buttonVariants } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { useAssistantStore } from "@/stores/assistant-store";
import { useAuthStore } from "@/stores/auth-store";
import { useTasksStore } from "@/stores/tasks-store";
import type { SessionMeta, SessionStatus } from "@/types";
import { NEW_SESSION } from "./agent/useStudioSessionRoute";
import { useStudio, useStudioAgent, useStudioProject } from "./studio-context";
import { studioProjectPath, switchEpisode } from "./studio-location";
import { useStudioStore } from "./studio-store";

const NO_EPISODES: never[] = [];

type SessionState = SessionStatus | "attention";

/** 行状态：等你确认（审批或提问）优先于运行状态，面板关闭时也能从侧栏读到。 */
function sessionState(session: SessionMeta): SessionState {
  return session.attention ? "attention" : session.status;
}

function SessionStateIcon({ state, className }: { state: SessionState; className?: string }) {
  const base = cn("size-3.5 shrink-0", className);
  if (state === "attention") return <Hand aria-hidden className={cn(base, "text-warn")} />;
  if (state === "running") return <Loader2 aria-hidden className={cn(base, "animate-spin text-primary")} />;
  if (state === "error") return <AlertCircle aria-hidden className={cn(base, "text-destructive")} />;
  if (state === "interrupted") return <PauseCircle aria-hidden className={cn(base, "text-warn")} />;
  return <CircleDot aria-hidden className={cn(base, "text-muted-foreground")} />;
}

const AGGREGATE_ORDER: SessionState[] = ["attention", "error", "running"];

/** 组头只汇总其余会话：等你确认优先，其次出错、运行中。 */
function aggregateState(sessions: SessionMeta[], openId: string | null): SessionState | null {
  const states = new Set(sessions.filter((s) => s.id !== openId).map(sessionState));
  return AGGREGATE_ORDER.find((state) => states.has(state)) ?? null;
}

function rowClass(current: boolean, rail: boolean) {
  return cn(
    "flex w-full min-w-0 items-center gap-2 rounded-lg text-left text-sm transition-colors outline-none",
    "hover:bg-muted focus-visible:ring-3 focus-visible:ring-ring/50",
    rail ? "h-9 justify-center px-0" : "min-h-9 px-2 py-1.5",
    current && "bg-primary/12 text-foreground",
  );
}

export function StudioSidebar() {
  const { t } = useTranslation("dashboard");
  const { location, layout, go } = useStudio();
  const [, navigate] = useLocation();
  const rail = layout.sidebar === "rail";
  const project = useStudioProject();
  const setPreference = useStudioStore((s) => s.setSidebarPreference);
  const title = project?.title || location.project;
  const settingsLabel = location.view === "settings" ? t("studio_back_to_workbench") : t("studio_project_settings");

  return (
    <nav
      aria-label={t("studio_sidebar_label")}
      data-testid="studio-sidebar"
      className={cn("surface-island flex min-h-0 min-w-0 flex-col gap-1 overflow-hidden", rail ? "p-1.5" : "p-2")}
    >
      <div className={cn("flex shrink-0 items-center gap-1", rail && "flex-col")}>
        <Link
          href={ROUTE_APP_STUDIO}
          aria-label={t("studio_back_to_projects")}
          title={t("studio_back_to_projects")}
          className={buttonVariants({ variant: "ghost", size: "icon-sm" })}
        >
          <ChevronLeft aria-hidden />
        </Link>
        {rail ? (
          <span
            aria-hidden
            title={title}
            className="grid size-8 place-items-center rounded-lg bg-primary/12 text-sm font-semibold text-primary"
          >
            {[...title][0]}
          </span>
        ) : (
          <h1 className="min-w-0 flex-1 truncate text-sm font-semibold" title={title}>
            {title}
          </h1>
        )}
        <Button
          variant="ghost"
          size="icon-sm"
          aria-label={rail ? t("studio_sidebar_expand") : t("studio_sidebar_collapse")}
          title={rail ? t("studio_sidebar_expand") : t("studio_sidebar_collapse")}
          disabled={rail && !layout.canExpandSidebar}
          className="disabled:pointer-events-auto disabled:cursor-not-allowed"
          onClick={() => setPreference(rail ? "full" : "rail")}
        >
          {rail ? <PanelLeftOpen aria-hidden /> : <PanelLeftClose aria-hidden />}
        </Button>
      </div>

      <EpisodeSection rail={rail} />
      <SessionSection rail={rail} />

      <div className="flex shrink-0 flex-col gap-0.5 border-t border-border pt-1">
        <TasksEntry rail={rail} />
        <button
          type="button"
          aria-label={settingsLabel}
          title={rail ? settingsLabel : undefined}
          className={rowClass(false, rail)}
          onClick={() => {
            if (location.view === "settings") {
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
    </nav>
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
    <section aria-labelledby="studio-episodes-heading" className="flex min-h-0 flex-1 flex-col gap-0.5">
      <h2
        id="studio-episodes-heading"
        className={rail ? "sr-only" : "shrink-0 px-2 pt-1 text-xs font-medium text-muted-foreground"}
      >
        {t("studio_episodes")}
      </h2>
      <div ref={listRef} data-testid="studio-episode-list" className="flex min-h-0 flex-1 flex-col gap-0.5 relative overflow-y-auto">
        {episodes.length === 0 && !rail ? (
          <div className="px-2 py-1.5 text-sm">
            <p className="font-medium">{t("studio_episode_empty_title")}</p>
            <p className="text-xs text-muted-foreground">{t("studio_episode_empty_hint")}</p>
          </div>
        ) : null}
        {episodes.map((episode) => {
          const isCurrent = episode.episode === current;
          const label = episode.title
            ? t("studio_episode_full", { episode: episode.episode, title: episode.title })
            : t("studio_episode_number", { episode: episode.episode });
          return (
            <button
              key={episode.episode}
              data-episode={episode.episode}
              type="button"
              aria-current={isCurrent ? "true" : undefined}
              aria-label={rail ? label : undefined}
              title={rail ? label : undefined}
              className={rowClass(isCurrent, rail)}
              onClick={() => go(switchEpisode(location, episode.episode))}
            >
              <span
                className={cn(
                  "grid h-6 min-w-6 shrink-0 place-items-center rounded-md px-1 text-xs font-semibold tabular-nums",
                  isCurrent ? "bg-primary text-primary-foreground" : "bg-muted text-muted-foreground",
                )}
              >
                {rail ? episode.episode : t("studio_episode_number", { episode: episode.episode })}
              </span>
              {rail || !episode.title ? null : (
                <span className="min-w-0 flex-1 truncate">{episode.title}</span>
              )}
            </button>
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
  const collapsed = useStudioStore((s) => s.sessionsCollapsed);
  const setCollapsed = useStudioStore((s) => s.setSessionsCollapsed);
  const [toDelete, setToDelete] = useState<SessionMeta | null>(null);
  const aggregate = aggregateState(sessions, location.session);
  const stateLabel = (state: SessionState) => t(`studio_session_status_${state}`);
  // 已经开着一个空白新会话时，新建按钮只是把它带到前面，不再叠一份。
  const newOpen = location.session === NEW_SESSION && draftOpen;

  return (
    <section
      data-testid="studio-sessions"
      data-state={collapsed ? "collapsed" : "expanded"}
      className={cn("flex shrink-0 flex-col gap-0.5 border-t border-border pt-1", !collapsed && "max-h-[40%] min-h-0")}
    >
      <div className={cn("flex shrink-0 items-center gap-0.5", rail && "flex-col")}>
        <button
          type="button"
          aria-expanded={!collapsed}
          aria-controls="studio-session-list"
          onClick={() => setCollapsed(!collapsed)}
          aria-label={aggregate ? `${t("studio_sessions")} · ${stateLabel(aggregate)}` : t("studio_sessions")}
          title={rail ? t("studio_sessions") : undefined}
          className={cn(rowClass(false, rail), !rail && "min-w-0 flex-1")}
        >
          {rail ? (
            <Sparkles aria-hidden className="size-4" />
          ) : (
            <>
              <ChevronRight aria-hidden className={cn("size-3.5 transition-transform", !collapsed && "rotate-90")} />
              <span className="min-w-0 flex-1 truncate text-left text-xs font-medium text-muted-foreground">
                {t("studio_sessions")}
              </span>
              {sessions.length > 0 ? <span className="text-xs text-muted-foreground tabular-nums">{sessions.length}</span> : null}
            </>
          )}
          {aggregate ? <SessionStateIcon state={aggregate} /> : null}
        </button>
        <Button
          variant="ghost"
          size="icon-sm"
          data-testid="studio-session-new"
          aria-label={t("studio_session_new")}
          title={t("studio_session_new")}
          aria-pressed={newOpen}
          onClick={(event) => openSession(NEW_SESSION, event.currentTarget)}
        >
          <Plus aria-hidden />
        </Button>
      </div>
      {collapsed ? null : (
        <div id="studio-session-list" className="relative flex min-h-0 flex-col gap-0.5 overflow-y-auto">
          {sessions.length === 0 && !rail ? (
            <p className="px-2 py-1 text-xs text-muted-foreground">{t("studio_sessions_empty")}</p>
          ) : null}
          {sessions.map((session) => {
            const open = session.id === location.session;
            const name = session.title || t("studio_session_untitled");
            const state = sessionState(session);
            const label = `${name} · ${stateLabel(state)}`;
            return (
              <div key={session.id} className="group/session relative flex min-w-0 items-center">
                <button
                  type="button"
                  data-session-id={session.id}
                  data-session-state={state}
                  aria-current={open ? "true" : undefined}
                  aria-label={label}
                  title={rail ? label : undefined}
                  className={cn(rowClass(open, rail), !rail && "pr-8")}
                  onClick={(event) => openSession(session.id, event.currentTarget)}
                >
                  <SessionStateIcon state={state} className={open && state !== "attention" ? "text-primary" : undefined} />
                  {rail ? null : (
                    <span className="flex min-w-0 flex-1 flex-col">
                      <span className="truncate">{name}</span>
                      <span className={cn("truncate text-xs", state === "attention" ? "text-warn" : "text-muted-foreground")}>
                        {stateLabel(state)}
                      </span>
                    </span>
                  )}
                </button>
                {rail ? null : (
                  <span className="absolute right-1 opacity-0 group-hover/session:opacity-100 has-focus-visible:opacity-100 has-aria-expanded:opacity-100">
                  <DropdownMenu>
                    <DropdownMenuTrigger
                      render={
                        <Button
                          variant="ghost"
                          size="icon-xs"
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
      <DeleteSessionDialog session={toDelete} onDelete={deleteSession} onClose={() => setToDelete(null)} />
    </section>
  );
}

function TasksEntry({ rail }: { rail: boolean }) {
  const { t } = useTranslation("dashboard");
  const stats = useTasksStore((s) => s.stats);
  const pending = stats.running + stats.queued;
  return (
    <Popover>
      <PopoverTrigger
        aria-label={t("studio_tasks")}
        title={rail ? t("studio_tasks") : undefined}
        className={rail ? "flex h-9 w-full min-w-0 items-center justify-center gap-2 rounded-lg px-0 text-left text-sm transition-colors outline-none hover:bg-muted focus-visible:ring-3 focus-visible:ring-ring/50" : "flex min-h-9 w-full min-w-0 items-center gap-2 rounded-lg px-2 py-1.5 text-left text-sm transition-colors outline-none hover:bg-muted focus-visible:ring-3 focus-visible:ring-ring/50"}
      >
        <ListChecks aria-hidden className="size-4" />
        {rail ? null : <span className="min-w-0 flex-1 truncate">{t("studio_tasks")}</span>}
        {pending > 0 && !rail ? (
          <span className="grid h-5 min-w-5 place-items-center rounded-full bg-primary px-1 text-xs font-semibold text-primary-foreground tabular-nums">
            {pending}
          </span>
        ) : null}
      </PopoverTrigger>
      <PopoverContent side="right" align="end" data-testid="studio-tasks-popover">
        <p className="text-sm font-medium">{t("studio_tasks")}</p>
        <p className="text-sm text-muted-foreground">
          {t("studio_tasks_summary", { running: stats.running, queued: stats.queued })}
        </p>
      </PopoverContent>
    </Popover>
  );
}

function AccountRow({ rail }: { rail: boolean }) {
  const { t } = useTranslation("dashboard");
  const [, navigate] = useLocation();
  const username = useAuthStore((s) => s.username) || t("studio_account_fallback");
  return (
    <button
      type="button"
      data-testid="studio-account"
      aria-label={rail ? `${username} · ${t("studio_global_settings")}` : undefined}
      title={rail ? `${username} · ${t("studio_global_settings")}` : undefined}
      className={rowClass(false, rail)}
      onClick={() => navigate(ROUTE_APP_SETTINGS)}
    >
      <span className="grid size-7 shrink-0 place-items-center rounded-full bg-primary text-xs font-semibold text-primary-foreground">
        <CircleUserRound aria-hidden className="size-4" />
      </span>
      {rail ? null : (
        <span className="flex min-w-0 flex-1 flex-col text-left">
          <span className="truncate font-medium">{username}</span>
          <span className="truncate text-xs text-muted-foreground">{t("studio_global_settings")}</span>
        </span>
      )}
    </button>
  );
}
