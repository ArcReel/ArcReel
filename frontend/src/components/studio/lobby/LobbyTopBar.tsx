import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useLocation } from "wouter";
import { ChevronRight, FolderOpen, Hand, Library, ListChecks, Loader2, LogOut, Settings, Sparkles } from "lucide-react";
import { cn } from "cn";
import { API } from "@/api";
import { ROUTE_APP_ASSETS, ROUTE_APP_SETTINGS } from "@/app-routes";
import { BRAND } from "@/branding";
import { Button, buttonVariants } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { useAuthStore } from "@/stores/auth-store";
import { useConfigStatusStore } from "@/stores/config-status-store";
import type { ActiveAgentSession, ProjectSummary, TaskItem } from "@/types";
import { isAbortError } from "@/utils/async";
import { buildStudioPath, studioProjectPath } from "../studio-location";

const ACTIVITY_POLL_MS = 10_000;

interface LobbyActivity {
  sessions: ActiveAgentSession[];
  tasks: TaskItem[];
}

/** 各项目的活跃会话与任务：大厅打开且页面可见时定时刷新，会话读取失败时隐藏过期状态。 */
function useLobbyActivity(): LobbyActivity {
  const [activity, setActivity] = useState<LobbyActivity>({ sessions: [], tasks: [] });
  useEffect(() => {
    let disposed = false;
    let controller: AbortController | null = null;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const load = async () => {
      if (document.visibilityState === "hidden") return;
      controller?.abort();
      const current = new AbortController();
      controller = current;
      const [sessions, tasks] = await Promise.allSettled([
        API.listActiveAgentSessions({ signal: current.signal }),
        API.getActiveTasks(null, { signal: current.signal }),
      ]);
      if (current.signal.aborted) return;
      setActivity((previous) => ({
        sessions: sessions.status === "fulfilled" ? sessions.value.sessions : [],
        tasks: tasks.status === "fulfilled" ? tasks.value.items : previous.tasks,
      }));
      for (const result of [sessions, tasks]) {
        if (result.status === "rejected" && !isAbortError(result.reason)) console.warn("[lobby] activity refresh failed", result.reason);
      }
    };
    const loop = async () => {
      await load();
      if (!disposed) timer = setTimeout(() => void loop(), ACTIVITY_POLL_MS);
    };
    const onVisible = () => {
      if (document.visibilityState === "visible") void load();
    };
    void loop();
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      disposed = true;
      controller?.abort();
      if (timer) clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, []);
  return activity;
}

/** 项目显示名：同标题的项目附上项目 ID，跨项目同名时也能分清。 */
function useProjectLabel(projects: readonly ProjectSummary[]) {
  const { t } = useTranslation("dashboard");
  const titles = new Map<string, string>();
  const counts = new Map<string, number>();
  for (const project of projects) {
    const title = project.title || project.name;
    titles.set(project.name, title);
    counts.set(title, (counts.get(title) ?? 0) + 1);
  }
  return (name: string) => {
    const title = titles.get(name) ?? name;
    return (counts.get(title) ?? 0) > 1 && title !== name ? t("studio_lobby_project_with_id", { title, name }) : title;
  };
}

const navClass = (current: boolean) =>
  cn(
    "inline-flex h-8 items-center gap-1.5 rounded-lg px-2.5 text-sm font-medium whitespace-nowrap transition-colors outline-none focus-visible:ring-3 focus-visible:ring-ring/50",
    current ? "bg-background text-foreground shadow-sm" : "text-muted-foreground hover:text-foreground",
  );

export function LobbyTopBar({ projects }: { projects: readonly ProjectSummary[] }) {
  const { t } = useTranslation(["dashboard", "common", "assets"]);
  const configComplete = useConfigStatusStore((s) => s.isComplete);
  const activity = useLobbyActivity();
  const label = useProjectLabel(projects);
  const existing = new Set(projects.map((project) => project.name));

  return (
    <header data-testid="lobby-topbar" className="glass-surface flex h-12 shrink-0 items-center gap-2 rounded-xl px-2">
      <div className="flex shrink-0 items-center gap-2 px-1">
        <img src="/logo-light.svg" alt="" className="size-7 dark:hidden" />
        <img src="/logo.svg" alt="" className="hidden size-7 dark:block" />
        <span className="text-sm font-semibold">{BRAND.name}</span>
      </div>
      <nav aria-label={t("studio_lobby_nav")} className="flex min-w-0 items-center gap-0.5 rounded-lg bg-muted/60 p-0.5">
        <span aria-current="page" className={navClass(true)}>
          <FolderOpen aria-hidden className="size-4" />
          {t("studio_lobby_projects")}
        </span>
        <Link href={ROUTE_APP_ASSETS} className={navClass(false)}>
          <Library aria-hidden className="size-4" />
          {t("studio_lobby_assets")}
        </Link>
      </nav>
      <span className="flex-1" />
      <ActiveAgents sessions={activity.sessions.filter((s) => existing.has(s.project_name))} label={label} />
      <LobbyTasks tasks={activity.tasks} label={label} />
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
      <AccountMenu />
    </header>
  );
}

function ActiveAgents({ sessions, label }: { sessions: ActiveAgentSession[]; label: (name: string) => string }) {
  const { t } = useTranslation("dashboard");
  const [open, setOpen] = useState(false);
  const [, navigate] = useLocation();
  if (sessions.length === 0) return null;
  const waiting = sessions.filter((s) => s.attention).length;
  const running = sessions.length - waiting;
  const summary = [
    running ? t("studio_lobby_agents_running", { count: running }) : null,
    waiting ? t("studio_lobby_agents_waiting", { count: waiting }) : null,
  ].filter(Boolean);
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger
        data-testid="lobby-agents"
        aria-label={`${t("studio_lobby_agents")} · ${summary.join(" · ")}`}
        className="inline-flex h-8 shrink-0 items-center gap-2 rounded-full border border-border bg-background/60 px-3 text-sm outline-none hover:bg-muted focus-visible:ring-3 focus-visible:ring-ring/50"
      >
        <Sparkles aria-hidden className="size-4 text-primary" />
        <span className="font-medium">{t("studio_lobby_agents")}</span>
        {running ? (
          <span className="inline-flex items-center gap-1 text-xs text-primary">
            <Loader2 aria-hidden className="size-3 animate-spin" />
            {running}
          </span>
        ) : null}
        {waiting ? (
          <span className="inline-flex items-center gap-1 text-xs text-warn">
            <Hand aria-hidden className="size-3" />
            {waiting}
          </span>
        ) : null}
      </PopoverTrigger>
      <PopoverContent align="end" className="w-80" data-testid="lobby-agents-popover">
        <p className="text-sm font-medium">{t("studio_lobby_agents_heading")}</p>
        <ul className="relative -mx-1 flex max-h-[60vh] flex-col gap-0.5 overflow-y-auto">
          {sessions.map((session) => {
            const state = session.attention ? "attention" : "running";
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
                  {state === "attention" ? (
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

function LobbyTasks({ tasks, label }: { tasks: TaskItem[]; label: (name: string) => string }) {
  const { t } = useTranslation("dashboard");
  const byProject = new Map<string, { running: number; queued: number }>();
  for (const task of tasks) {
    const entry = byProject.get(task.project_name) ?? { running: 0, queued: 0 };
    if (task.status === "running") entry.running += 1;
    else if (task.status === "queued") entry.queued += 1;
    byProject.set(task.project_name, entry);
  }
  const pending = [...byProject.values()].reduce((sum, entry) => sum + entry.running + entry.queued, 0);
  return (
    <Popover>
      <PopoverTrigger
        data-testid="lobby-tasks"
        aria-label={pending ? `${t("studio_tasks")} · ${pending}` : t("studio_tasks")}
        title={t("studio_tasks")}
        className="relative inline-flex size-8 shrink-0 items-center justify-center rounded-lg outline-none hover:bg-muted focus-visible:ring-3 focus-visible:ring-ring/50 [&_svg]:size-4"
      >
        <ListChecks aria-hidden />
        {pending > 0 ? (
          <span className="absolute -top-0.5 -right-0.5 grid h-4 min-w-4 place-items-center rounded-full bg-primary px-1 text-xs leading-none font-semibold text-primary-foreground tabular-nums">
            {pending}
          </span>
        ) : null}
      </PopoverTrigger>
      <PopoverContent align="end" className="w-72" data-testid="lobby-tasks-popover">
        <p className="text-sm font-medium">{t("studio_lobby_tasks_heading")}</p>
        {byProject.size === 0 ? (
          <p className="text-sm text-muted-foreground">{t("studio_lobby_tasks_empty")}</p>
        ) : (
          <ul className="relative -mx-1 flex max-h-[60vh] flex-col gap-0.5 overflow-y-auto">
            {[...byProject].map(([project, counts]) => (
              <li key={project}>
                <Link
                  href={studioProjectPath(project)}
                  className="flex min-w-0 flex-col rounded-lg px-2 py-1.5 outline-none hover:bg-muted focus-visible:ring-3 focus-visible:ring-ring/50"
                >
                  <span className="truncate text-sm">{label(project)}</span>
                  <span className="text-xs text-muted-foreground">{t("studio_tasks_summary", counts)}</span>
                </Link>
              </li>
            ))}
          </ul>
        )}
      </PopoverContent>
    </Popover>
  );
}

function AccountMenu() {
  const { t } = useTranslation(["dashboard", "common"]);
  const username = useAuthStore((s) => s.username) || t("studio_account_fallback");
  const signedIn = useAuthStore((s) => s.token !== null);
  const logout = useAuthStore((s) => s.logout);
  return (
    <Popover>
      <PopoverTrigger
        data-testid="lobby-account"
        aria-label={t("studio_lobby_account", { name: username })}
        className="grid size-8 shrink-0 place-items-center rounded-full bg-primary text-xs font-semibold text-primary-foreground outline-none focus-visible:ring-3 focus-visible:ring-ring/50"
      >
        {[...username][0]?.toUpperCase()}
      </PopoverTrigger>
      <PopoverContent align="end" className="w-56">
        <p className="truncate text-sm font-medium" title={username}>{username}</p>
        {signedIn ? (
          <Button variant="outline" size="sm" onClick={logout}>
            <LogOut aria-hidden data-icon="inline-start" />
            {t("common:logout")}
          </Button>
        ) : (
          <p className="text-sm text-muted-foreground">{t("studio_lobby_auth_off")}</p>
        )}
      </PopoverContent>
    </Popover>
  );
}
