import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useLocation } from "wouter";
import { AlertCircle, ChevronRight, FolderOpen, Hand, Library, Loader2, Settings } from "lucide-react";
import { cn } from "cn";
import { API } from "@/api";
import { ROUTE_APP_ASSETS, ROUTE_APP_SETTINGS, ROUTE_APP_STUDIO } from "@/app-routes";
import { BRAND } from "@/branding";
import { useProjectsStore } from "@/stores/projects-store";
import { useSegmentThumb } from "@/components/ui/segmented-control";
import { useProjectLabels } from "./useProjectLabels";
import { buttonVariants } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { BrandOrb } from "@/components/ui/orb";
import { useTaskRefresh } from "@/hooks/useTaskRefresh";
import { AccountRow } from "./AccountRow";
import { TaskCenterPopover } from "./TaskCenterPopover";
import { useConfigStatusStore } from "@/stores/config-status-store";
import type { ActiveAgentSession } from "@/types";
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
        if (!signal.aborted) setSessions(sessions);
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

const navClass = (current: boolean) =>
  cn(
    "relative inline-flex h-8 items-center gap-1.5 rounded-full px-3 text-sm font-medium whitespace-nowrap transition-colors outline-none focus-visible:ring-3 focus-visible:ring-ring/50",
    current ? "text-foreground" : "text-muted-foreground hover:text-foreground",
  );

export function GlobalTopBar({ labels: suppliedLabels }: { labels?: ReadonlyMap<string, string> }) {
  const { t } = useTranslation(["dashboard", "common", "assets"]);
  const configComplete = useConfigStatusStore((s) => s.isComplete);
  const [location] = useLocation();
  const path = location.replace(/\/$/, "");
  const { group, thumb } = useSegmentThumb<HTMLElement>(path, 2);
  const projects = useProjectsStore(s => s.projects);
  const projectLabels = useProjectLabels(projects);
  const labels = suppliedLabels ?? (projects.length ? projectLabels : undefined);
  const sessions = useActiveAgents();
  useTaskRefresh(null);
  const label = (name: string) => labels?.get(name) ?? name;

  return (
    <header data-testid="lobby-topbar" className="glass-surface flex h-[52px] shrink-0 items-center gap-2 rounded-[1.125rem] px-3">
      <div className="flex shrink-0 items-center gap-2 px-1">
        <img src="/logo-light.svg" alt="" className="size-7 dark:hidden" />
        <img src="/logo.svg" alt="" className="hidden size-7 dark:block" />
        <span className="hidden text-base font-semibold md:inline">{BRAND.name}</span>
      </div>
      <nav ref={group} aria-label={t("studio_lobby_nav")} className="sg-seg relative flex min-w-0 items-center gap-0.5 rounded-full bg-accent/75 p-[3px]">
        <span ref={thumb} aria-hidden className="sg-seg-thumb" />
        <Link href={ROUTE_APP_STUDIO} aria-current={path === ROUTE_APP_STUDIO ? "page" : undefined} className={navClass(path === ROUTE_APP_STUDIO)}>
          <FolderOpen aria-hidden className="size-4" />
          {t("studio_lobby_projects")}
        </Link>
        <Link href={ROUTE_APP_ASSETS} aria-current={path === ROUTE_APP_ASSETS ? "page" : undefined} className={navClass(path === ROUTE_APP_ASSETS)}>
          <Library aria-hidden className="size-4" />
          {t("studio_lobby_assets")}
        </Link>
      </nav>
      <span className="flex-1" />
      <ActiveAgents sessions={sessions.filter((s) => !labels || labels.has(s.project_name))} label={label} />
      <TaskCenterPopover labels={labels} />
      <Link
        href={ROUTE_APP_SETTINGS}
        aria-label={t("studio_global_settings")}
        title={t("studio_global_settings")}
        className={cn(buttonVariants({ variant: "ghost", size: "icon-sm" }), "relative")}
      >
        <Settings aria-hidden />
        {!configComplete && (
          <span role="img" aria-label={t("common:config_incomplete")} className="absolute top-1 right-1 size-2 rounded-full bg-warn" />
        )}
      </Link>
      <AccountRow global />
    </header>
  );
}

function ActiveAgents({ sessions, label }: { sessions: ActiveAgentSession[]; label: (name: string) => string }) {
  const { t } = useTranslation("dashboard");
  const [open, setOpen] = useState(false);
  const [, navigate] = useLocation();
  if (sessions.length === 0) return null;
  const waiting = sessions.filter((s) => s.attention).length;
  const errors = sessions.filter((s) => !s.attention && s.status === "error").length;
  const running = sessions.length - waiting - errors;
  const summary = [
    running ? t("studio_lobby_agents_running", { n: running }) : null,
    waiting ? t("studio_lobby_agents_waiting", { n: waiting }) : null,
    errors ? t("studio_agents_error", { n: errors }) : null,
  ].filter(Boolean);
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger
        data-testid="lobby-agents"
        aria-label={`${t("studio_lobby_agents")} · ${summary.join(" · ")}`}
        className="inline-flex h-8 shrink-0 items-center gap-2 rounded-full border border-border bg-background/60 px-3 text-sm outline-none hover:bg-muted focus-visible:ring-3 focus-visible:ring-ring/50"
      >
        <BrandOrb size="sm" busy={running > 0} />
        <span className="font-medium">{t("studio_lobby_agents")}</span>
        {running ? (
          <span className="inline-flex items-center gap-1 text-xs text-primary">
            <Loader2 aria-hidden className="size-3 animate-spin" />
            {running}
          </span>
        ) : null}
        {errors > 0 && <span className="sg-status" data-state="failed">{errors}</span>}
        {waiting ? (
          <span className="inline-flex items-center gap-1 text-xs text-warn">
            <Hand aria-hidden className="size-3" />
            {waiting}
          </span>
        ) : null}
      </PopoverTrigger>
      <PopoverContent align="end" className="glass-surface w-80 rounded-2xl" data-testid="lobby-agents-popover">
        <p className="text-sm font-medium">{t("studio_lobby_agents_heading")}</p>
        <ul className="relative -mx-1 flex max-h-[60vh] flex-col gap-0.5 overflow-y-auto">
          {sessions.map((session) => {
            const state = session.attention ? "attention" : session.status;
            const name = session.title || t("studio_session_untitled");
            return (
              <li key={`${session.project_name}\u0000${session.id}`}>
                <button
                  type="button"
                  data-session-id={session.id}
                  data-project={session.project_name}
                  className="flex w-full min-w-0 items-center gap-2 rounded-lg px-2 py-1.5 text-left outline-none hover:bg-muted focus-visible:ring-3 focus-visible:ring-ring/50"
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
                  {state === "error" ? <AlertCircle aria-hidden className="size-4 text-destructive" /> : state === "attention" ? (
                    <Hand aria-hidden className="size-3.5 shrink-0 text-warn" />
                  ) : (
                    <Loader2 aria-hidden className="size-3.5 shrink-0 animate-spin text-primary" />
                  )}
                  <span className="flex min-w-0 flex-1 flex-col">
                    <span className="truncate text-sm">
                      {session.episode_id && <>{t("studio_episode_number", { episode: session.episode_id })} · </>}
                      {name}
                    </span>
                    <span className="truncate text-xs text-muted-foreground">
                      {label(session.project_name)} · {t(`studio_session_status_${state}`)}
                    </span>
                  </span>
                  <ChevronRight aria-hidden className="size-3.5 shrink-0 text-muted-foreground" />
                </button>
              </li>
            );
          })}
        </ul>
      </PopoverContent>
    </Popover>
  );
}
