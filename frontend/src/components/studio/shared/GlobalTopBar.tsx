import { DesktopUpdatePill } from "@/desktop/DesktopWindowBridge";
import { getDesktopHost, useTopBarChrome } from "@/desktop/host";
import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useLocation } from "wouter";
import { ChevronDown, ChevronRight, FolderOpen, Hand, Library, Loader2, Settings } from "lucide-react";
import { cn } from "cn";
import { API } from "@/api";
import { ROUTE_APP_ASSETS, ROUTE_APP_SETTINGS, ROUTE_APP_STUDIO } from "@/app-routes";
import { preloadGlobalRoute } from "@/route-chunks";
import { preloadWorkbench } from "@/workbench-chunk";
import { warmAgentPanel } from "../studio-stage-chunks";
import { BRAND } from "@/branding";
import { buttonVariants } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTitle, PopoverTrigger } from "@/components/ui/popover";
import { BrandOrb } from "@/components/ui/orb";
import { useSegmentThumb } from "@/components/ui/segmented-control";
import { useProjectsStore } from "@/stores/projects-store";
import { getProjectDisplayName } from "@/utils/projects/project-display";
import { projectIndex } from "../lobby/model/lobby-projects";
import { useTaskRefresh } from "@/hooks/useTaskRefresh";
import { AccountRow } from "./AccountRow";
import { TaskCenterPopover } from "./TaskCenterPopover";
import { useConfigStatusStore } from "@/stores/config-status-store";
import { sessionActivity, type ActiveAgentSession } from "@/types/agent/assistant";
import { reportNonAbortError } from "@/utils/async";
import { buildStudioPath } from "../studio-location";

const ACTIVITY_POLL_MS = 10_000;
const ACTIVITY_TIMEOUT_MS = 8_000;

function useActiveAgents() {
  const [sessions, setSessions] = useState<ActiveAgentSession[]>([]);
  useEffect(() => {
    let controller: AbortController | undefined;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const stop = () => {
      clearTimeout(timer);
      controller?.abort();
    };
    const refresh = () => {
      stop();
      if (document.visibilityState === "hidden") return;
      controller = new AbortController();
      const scope = controller.signal;
      const signal = AbortSignal.any([scope, AbortSignal.timeout(ACTIVITY_TIMEOUT_MS)]);
      void API.listActiveAgentSessions({ signal }).then(({ sessions }) => {
        if (!signal.aborted) setSessions(sessions.filter((s) => sessionActivity(s) !== "idle"));
      }).catch((error: unknown) => {
        if (!scope.aborted) setSessions([]);
        reportNonAbortError("lobby sessions", error, scope);
      });
      timer = setTimeout(refresh, ACTIVITY_POLL_MS);
    };
    refresh();
    document.addEventListener("visibilitychange", refresh);
    return () => {
      stop();
      document.removeEventListener("visibilitychange", refresh);
    };
  }, []);
  return sessions;
}

function useGlobalSections() {
  const { t } = useTranslation(["dashboard", "common"]);
  return [
    [ROUTE_APP_STUDIO, FolderOpen, t("studio_lobby_projects")],
    [ROUTE_APP_ASSETS, Library, t("studio_materials")],
    [ROUTE_APP_SETTINGS, Settings, t("common:settings")],
  ] as const;
}

export function GlobalNav({ current, mobile = false }: { current: string; mobile?: boolean }) {
  const { t } = useTranslation(["dashboard", "common"]);
  const sections = useGlobalSections();
  const items = mobile ? sections : sections.slice(0, 2);
  const { group, thumb } = useSegmentThumb<HTMLElement>(current, items.length);
  const configComplete = useConfigStatusStore((s) => s.isComplete);
  return (
    <nav ref={group} aria-label={t("studio_lobby_nav")} data-testid={mobile ? "mobile-global-nav" : undefined}
      className={cn("sg-seg relative flex shrink-0 items-center gap-0.5 p-[3px]",
        mobile ? "glass-surface mx-auto max-w-md rounded-2xl" : "rounded-full bg-accent/75")}>
      <span ref={thumb} aria-hidden hidden={!mobile && current === ROUTE_APP_SETTINGS} className="sg-seg-thumb" />
      {items.map(([href, Icon, title]) => {
        const active = current === href;
        return (
          <Link key={href} href={href}
            onPointerEnter={() => preloadGlobalRoute(href)} onFocus={() => preloadGlobalRoute(href)}
            onClick={active && href === ROUTE_APP_SETTINGS ? (event) => event.preventDefault() : undefined}
            aria-label={title} title={title} aria-current={active ? "page" : undefined}
            data-selected={active || undefined}
            className={cn(
              "relative inline-flex items-center text-sm font-medium whitespace-nowrap transition-colors outline-none focus-visible:ring-3 focus-visible:ring-ring/50",
              mobile ? "sg-press h-[44px] min-w-0 flex-1 flex-col justify-center gap-0.5 rounded-xl px-1 text-xs"
                : "h-8 gap-1.5 rounded-full px-2 md:px-3",
              active ? "text-foreground" : "text-muted-foreground hover:text-foreground",
            )}>
            <Icon aria-hidden className={mobile ? "size-5" : "size-4"} />
            <span className={mobile ? "max-w-full truncate" : "hidden min-[900px]:inline"}>{title}</span>
            {href === ROUTE_APP_SETTINGS && !configComplete && (
              <span role="img" aria-label={t("common:config_incomplete")} className="absolute top-1 left-[calc(50%+0.55rem)] size-2 rounded-full bg-warn" />
            )}
          </Link>
        );
      })}
    </nav>
  );
}

type EpisodeOrders = ReadonlyMap<string, readonly number[]>;

export function GlobalTopBar({ mobile, current }: { mobile: boolean; current: string }) {
  const { t } = useTranslation(["dashboard", "common", "assets"]);
  const desktop = getDesktopHost();
  const chrome = useTopBarChrome("global");
  const configComplete = useConfigStatusStore((s) => s.isComplete);
  const sections = useGlobalSections();
  const settings = current === ROUTE_APP_SETTINGS;
  const projects = useProjectsStore((s) => s.projects);
  const { labels, episodeOrders } = useMemo(() => projectIndex(
    projects,
    project => getProjectDisplayName(project.title, t("untitled_project")),
    (title, name) => t("studio_lobby_project_with_id", { title, name }),
  ), [projects, t]);
  const sessions = useActiveAgents();
  useTaskRefresh(null);
  const label = (name: string) => labels.get(name) ?? name;

  return (
    <header data-testid="lobby-topbar" {...chrome}
      className={cn("flex shrink-0 items-center gap-0.5 px-1 sm:gap-2 sm:px-3", chrome.className)}>
      <div className={cn("flex items-center gap-2 px-1", mobile ? "min-w-0" : "shrink-0")}>
        <img src="/logo-light.svg" alt="" className="size-7 dark:hidden" />
        <img src="/logo.svg" alt="" className="hidden size-7 dark:block" />
        {mobile ? (
          <span className="truncate text-base font-semibold">{sections.find(([href]) => href === current)?.[2]}</span>
        ) : <span className="hidden text-base font-semibold lg:inline">{BRAND.name}</span>}
      </div>
      {!mobile && <GlobalNav current={current} />}
      <span className="flex-1" />
      {desktop?.mode === "remote" && (
        <span title={desktop.target.label} className="max-w-36 truncate rounded-full bg-foreground/5 px-2 py-0.5 text-xs text-muted-foreground">
          {desktop.target.label}
        </span>
      )}
      <DesktopUpdatePill />
      <ActiveAgents episodeOrders={episodeOrders} sessions={sessions} label={label} />
      <TaskCenterPopover labels={labels} />
      {!mobile && (
        <Link
          href={ROUTE_APP_SETTINGS}
          onPointerEnter={() => preloadGlobalRoute(ROUTE_APP_SETTINGS)}
          onFocus={() => preloadGlobalRoute(ROUTE_APP_SETTINGS)}
          aria-current={settings ? "page" : undefined}
          onClick={settings ? (event) => event.preventDefault() : undefined}
          aria-label={t("studio_global_settings")}
          title={t("studio_global_settings")}
          className={cn(buttonVariants({ variant: "ghost", size: "icon-sm" }), "relative rounded-full",
            settings && "bg-primary/12 text-primary ring-1 ring-primary/25 hover:bg-primary/15")}
        >
          <Settings aria-hidden />
          {!configComplete && (
            <span role="img" aria-label={t("common:config_incomplete")} className="absolute top-1 right-1 size-2 rounded-full bg-warn" />
          )}
        </Link>
      )}
      <AccountRow global />
    </header>
  );
}

const agentStyles = {
  running: { Icon: Loader2, color: "text-primary", well: "bg-primary/12" },
  attention: { Icon: Hand, color: "text-warn", well: "bg-warn/14" },
};

function ActiveAgents({ sessions, label, episodeOrders }: {
  sessions: ActiveAgentSession[];
  label: (name: string) => string;
  episodeOrders: EpisodeOrders;
}) {
  const { t } = useTranslation("dashboard");
  const [open, setOpen] = useState(false);
  const [, navigate] = useLocation();
  const waiting = sessions.filter((s) => sessionActivity(s) === "waiting").length;
  const running = sessions.length - waiting;
  const statuses = ([
    { state: "running", count: running, text: t("studio_lobby_agents_running", { n: running }) },
    { state: "attention", count: waiting, text: t("studio_lobby_agents_waiting", { n: waiting }) },
  ] as const).filter(({ count }) => count > 0);
  const empty = t("studio_lobby_agents_empty");
  const summary = statuses.map(({ text }) => text).join(" · ") || empty;
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger
        data-testid="lobby-agents"
        aria-label={`${t("studio_lobby_agents")} · ${summary}`}
        data-status={waiting ? "attention" : running ? "running" : "idle"}
        className="sg-agent-capsule sg-press inline-flex h-[36px] shrink-0 items-center gap-2 rounded-full pr-3 pl-1.5 duration-150 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
      >
        <BrandOrb size="md" busy={running > 0} />
        <span className={cn("text-[13px] font-semibold tracking-tight", sessions.length ? "text-foreground max-sm:hidden" : "text-muted-foreground")}>
          {t("studio_lobby_agents")}
        </span>
        {statuses.length ? (
          <>
            <span aria-hidden className="h-3.5 w-px bg-border/80 max-sm:hidden" />
            <span className="inline-flex items-center gap-2.5 max-sm:gap-1.5">
              {statuses.map(({ state, text, count }) => (
                <span key={state} className={cn("inline-flex items-center gap-1.5 text-xs font-medium whitespace-nowrap tabular-nums max-sm:gap-1", agentStyles[state].color)}>
                  <span aria-hidden className={cn("size-1.5 rounded-full bg-current", state === "running" && "shadow-[0_0_6px_var(--primary)] in-data-[sg-motion=full]:animate-pulse")} />
                  <span className="hidden sm:inline">{text}</span>
                  <span className="sm:hidden">{count}</span>
                </span>
              ))}
            </span>
          </>
        ) : <ChevronDown aria-hidden className="size-3.5 text-muted-foreground" />}
      </PopoverTrigger>
      <PopoverContent align="end" sideOffset={10} className="glass-surface w-80 max-w-[95vw] gap-0 rounded-2xl p-0" data-testid="lobby-agents-popover">
        <div className="flex shrink-0 items-center justify-between border-b border-border/60 px-3.5 py-2.5">
          <PopoverTitle className="text-xs font-semibold text-foreground">{t("studio_lobby_agents_heading")}</PopoverTitle>
          {!!sessions.length && <span className="rounded-full bg-muted px-2 text-xs font-medium text-muted-foreground tabular-nums">{sessions.length}</span>}
        </div>
        {!sessions.length ? (
          <p className="flex flex-col items-center gap-2 px-4 py-6 text-center text-sm text-muted-foreground">
            <BrandOrb size="sm" />
            {empty}
          </p>
        ) : (
          <ul className="flex max-h-[60vh] flex-col gap-0.5 overflow-y-auto p-1.5">
            {sessions.map((session) => {
              const group = sessionActivity(session) === "waiting" ? "attention" : "running";
              const { Icon, color, well } = agentStyles[group];
              const position = session.episode_id
                ? (episodeOrders.get(session.project_name)?.indexOf(session.episode_id) ?? -1) + 1 : 0;
              const name = session.title || t("studio_session_untitled");
              return (
                <li key={`${session.project_name}\u0000${session.id}`}>
                  <button
                    type="button"
                    data-session-id={session.id}
                    data-project={session.project_name}
                    className="group flex w-full min-w-0 items-center gap-2.5 rounded-xl px-2.5 py-2 text-left transition-colors outline-none hover:bg-muted/80 focus-visible:ring-3 focus-visible:ring-ring/50"
                    onPointerEnter={() => {
                      preloadWorkbench();
                      warmAgentPanel();
                    }}
                    onFocus={() => {
                      preloadWorkbench();
                      warmAgentPanel();
                    }}
                    onClick={() => {
                      setOpen(false);
                      navigate(
                        buildStudioPath({
                          project: session.project_name,
                          view: "workbench",
                          episode: session.episode_id,
                          stage: "script",
                          selection: null,
                          session: session.id,
                          approvalId: null,
                          settingsTab: null,
                        }),
                      );
                    }}
                  >
                    <span className={cn("grid size-7 shrink-0 place-items-center rounded-full", color, well)}>
                      <Icon aria-hidden className={cn("size-3.5", group === "running" && "in-data-[sg-motion=full]:animate-spin")} />
                    </span>
                    <span className="flex min-w-0 flex-1 flex-col">
                      <span className="truncate text-[13px] font-medium text-foreground">
                        {session.episode_id != null && <>{position > 0
                          ? t("common:episode_position_name", { position })
                          : t("studio_episode_number", { episode: session.episode_id })} · </>}
                        {name}
                      </span>
                      <span className="flex min-w-0 items-center gap-1 text-xs text-muted-foreground">
                        <span className="truncate">{label(session.project_name)}</span>
                        <span className="shrink-0"> · </span>
                        <span className={cn("shrink-0", color)}>
                          {t(`studio_session_status_${group}`)}
                        </span>
                      </span>
                    </span>
                    <ChevronRight aria-hidden className="size-3.5 shrink-0 text-muted-foreground/70 transition-transform group-hover:text-foreground in-data-[sg-motion=full]:group-hover:translate-x-0.5" />
                  </button>
                </li>
              );
            })}
          </ul>
        )}
      </PopoverContent>
    </Popover>
  );
}
