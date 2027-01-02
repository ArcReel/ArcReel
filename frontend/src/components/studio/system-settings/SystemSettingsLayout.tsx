import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Link, useLocation, useSearch } from "wouter";
import {
  AlertTriangle,
  BarChart3,
  ChevronLeft,
  Info,
  HardDrive,
  Plug,
  SlidersHorizontal,
  Sparkles,
  Store,
  type LucideIcon,
} from "lucide-react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";

import { API } from "@/api";
import { parseSettingsSection, SETTINGS_PAGES, settingsPageOf, settingsSectionPath, type SettingsPage, type SettingsSection } from "@/app-routes";
import { SettingsBody } from "@/components/studio/system-settings/SettingsBody";
import { readSettingsReturnSource } from "@/components/studio/shared/return-to";
import { buttonVariants } from "@/components/ui/button";
import { useHarnessStatusStore, useInUseHarnessUpdates } from "@/stores/harness-status-store";
import { useConfigStatusStore, useSectionConfigIssues } from "@/stores/config-status-store";
import { isAbortError } from "@/utils/async";
import { getProjectDisplayName } from "@/utils/projects/project-display";
import { lazyNamed } from "@/utils/lazy-component";
import { LazyBoundary } from "@/components/shared/LazyBoundary";
import { SettingsNextStep } from "@/onboarding/SettingsNextStep";
import { FileRowsSkeleton } from "../shared/StudioSkeleton";
import { useRevealSettingsLink } from "./useRevealSettingsLink";
import { GeneralSettingsView } from "./GeneralSettingsView";

const StorageSettingsView = lazyNamed(() => import("./StorageSettingsView"), "StorageSettingsView");
const ProvidersSettingsView = lazyNamed(() => import("./ProvidersSettingsView"), "ProvidersSettingsView");
const AgentSettingsView = lazyNamed(() => import("./AgentSettingsView"), "AgentSettingsView");
const MarketSection = lazyNamed(() => import("./market/MarketSection"), "MarketSection");
const UsageSettingsView = lazyNamed(() => import("./UsageSettingsView"), "UsageSettingsView");
const AboutSettingsView = lazyNamed(() => import("./AboutSettingsView"), "AboutSettingsView");

const PRELOADERS: Partial<Record<SettingsPage, () => void>> = {
  storage: StorageSettingsView.preload,
  providers: ProvidersSettingsView.preload,
  agent: AgentSettingsView.preload,
  market: MarketSection.preload,
  usage: UsageSettingsView.preload,
  about: AboutSettingsView.preload,
};

interface PageDef {
  labelKey: string;
  group?: string;
  icon: LucideIcon;
  /** 导航指向的默认分区；深链可以落到同页的其他分区。 */
  section: SettingsSection;
}

const PAGES: Record<SettingsPage, PageDef> = {
  general: { group: "settings_system", labelKey: "settings_nav_general", icon: SlidersHorizontal, section: "general" },
  storage: { labelKey: "settings_nav_storage", icon: HardDrive, section: "media-storage" },
  providers: {
    group: "settings_ai",
    labelKey: "settings_nav_providers",
    icon: Plug,
    section: "providers",
  },
  agent: {
    labelKey: "settings_nav_agent",
    icon: Sparkles,
    section: "arcreel-agent",
  },
  market: { labelKey: "market_section_title", icon: Store, section: "market" },
  usage: { group: "settings_stats", labelKey: "settings_nav_usage", icon: BarChart3, section: "usage" },
  about: { labelKey: "settings_nav_about", icon: Info, section: "about" },
};

/** section 驱动导航与内容，刷新、深链和离开拦截共用同一地址。 */
export function SystemSettingsLayout() {
  const { t } = useTranslation(["common", "dashboard"]);
  const search = useSearch();
  const section = parseSettingsSection(search);
  const page = settingsPageOf(section);
  const reveal = useRevealSettingsLink();

  const inUseUpdates = useInUseHarnessUpdates();
  const configIssues = useSectionConfigIssues();
  const fetchConfigStatus = useConfigStatusStore((s) => s.fetch);
  useEffect(() => {
    void fetchConfigStatus();
    void useHarnessStatusStore.getState().checkUpdates({ force: false });
  }, [fetchConfigStatus]);
  const issuePages = useMemo(() => new Set(configIssues.map((issue) => settingsPageOf(issue.section))), [configIssues]);

  return (
    <div className="flex min-h-0 min-w-0 flex-1 flex-col gap-2 md:flex-row">
      <nav
        aria-label={t("common:settings")}
        className="surface-island relative flex w-14 shrink-0 flex-col gap-1 overflow-y-auto p-1.5 max-md:w-full max-md:flex-row max-md:overflow-visible min-[1180px]:w-[224px] min-[1180px]:p-2"
      >
        <SettingsBackButton />
        <div className="hidden flex-col gap-0.5 px-2 pt-2 pb-1 min-[1180px]:flex">
          <h1 className="text-lg font-semibold tracking-tight">{t("common:settings")}</h1>
          <p className="text-xs text-muted-foreground">{t("dashboard:settings_nav_scope")}</p>
        </div>
        <ul className="flex min-w-0 flex-col gap-0.5 border-t border-border pt-1 max-md:flex-row max-md:snap-x max-md:scroll-px-4 max-md:px-4 sg-settings-strip max-md:overflow-x-auto max-md:overscroll-x-contain max-md:border-t-0 max-md:pt-0 max-md:[scrollbar-width:none] min-[1180px]:border-t-0 min-[1180px]:pt-0">
          {SETTINGS_PAGES.map((id) => {
            const def = PAGES[id];
            const label = t(`dashboard:${def.labelKey}`);
            const active = id === page;
            const Icon = def.icon;
            return (
              <li key={id} className={cn(
                "max-md:shrink-0 max-md:snap-center",
                id === "providers" && "min-[1180px]:mt-3",
                (id === "usage" || id === "general") && "mt-2 max-md:mt-0 min-[1180px]:mt-3",
              )}>
                {def.group && (
                  <h2 className="hidden px-2 pb-1.5 text-xs font-semibold tracking-wide text-subtle-foreground min-[1180px]:block">
                    {t(`dashboard:${def.group}`)}
                  </h2>
                )}
                <Link
                  ref={active ? reveal : undefined}
                  href={settingsSectionPath(def.section)}
                  onPointerEnter={PRELOADERS[id]}
                  onFocus={PRELOADERS[id]}
                  onClick={active ? (event) => event.preventDefault() : undefined}
                  replace
                  aria-current={active ? "page" : undefined}
                  title={label}
                  className={cn(
                    "sg-press relative flex max-md:h-[44px] max-md:rounded-full max-md:px-3 md:min-h-9 items-center justify-center gap-2 md:rounded-lg text-sm transition-colors outline-none focus-visible:ring-3 focus-visible:ring-ring/50 min-[1180px]:justify-start min-[1180px]:px-2 min-[1180px]:py-1.5",
                    active ? "bg-primary/10 font-medium text-foreground shadow-[inset_0_0_0_1px_var(--sg-brand-soft-2)]" : "text-subtle-foreground hover:bg-muted hover:text-foreground",
                  )}
                >
                  <Icon aria-hidden className={cn("size-4 shrink-0", active ? "text-primary" : "text-muted-foreground")} />
                  <span className="sr-only max-md:not-sr-only max-md:whitespace-nowrap min-[1180px]:not-sr-only min-[1180px]:min-w-0 min-[1180px]:flex-1 min-[1180px]:wrap-anywhere">
                    {label}
                  </span>
                  {issuePages.has(id) ? (
                    <span
                      role="img"
                      aria-label={t("dashboard:config_incomplete")}
                      className="absolute max-md:static top-1 right-1 text-warn min-[1180px]:static"
                    >
                      <AlertTriangle aria-hidden className="size-3.5" />
                    </span>
                  ) : id === "agent" && inUseUpdates.length > 0 && (
                    <span
                      role="img"
                      aria-label={t("dashboard:agent_cli_updates_available", { count: inUseUpdates.length })}
                      className="absolute max-md:static top-1.5 right-1.5 size-2 rounded-full bg-primary min-[1180px]:static"
                    />
                  )}
                </Link>
              </li>
            );
          })}
        </ul>
      </nav>
      <div className="surface-island flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
        {(page === "providers" || page === "agent") && <SettingsNextStep page={page} />}
        <SettingsPageContent key={page} page={page} section={section} />
      </div>
    </div>
  );
}

function SettingsPageContent({ page, section }: { page: SettingsPage; section: SettingsSection }) {
  switch (page) {
    case "general":
      return (
        <SettingsBody tier="constrained">
          <GeneralSettingsView />
        </SettingsBody>
      );
    case "storage":
      return (
        <LazyBoundary variant="pane" fallback={<SettingsBody tier="constrained"><FileRowsSkeleton /></SettingsBody>}>
          <StorageSettingsView section={section} />
        </LazyBoundary>
      );
    case "providers":
      return (
        <LazyBoundary variant="pane" fallback={<SettingsBody tier="constrained"><FileRowsSkeleton /></SettingsBody>}>
          <ProvidersSettingsView section={section} />
        </LazyBoundary>
      );
    case "agent":
      return (
        <LazyBoundary variant="pane" fallback={<SettingsBody tier="constrained"><FileRowsSkeleton /></SettingsBody>}>
          <AgentSettingsView section={section} />
        </LazyBoundary>
      );
    case "market":
      return (
        <SettingsBody tier="full">
          <LazyBoundary variant="pane" fallback={<FileRowsSkeleton />}>
            <MarketSection />
          </LazyBoundary>
        </SettingsBody>
      );
    case "usage":
      return (
        <SettingsBody tier="full">
          <LazyBoundary variant="pane" fallback={<FileRowsSkeleton />}>
            <UsageSettingsView />
          </LazyBoundary>
        </SettingsBody>
      );
    case "about":
      return (
        <SettingsBody tier="constrained">
          <LazyBoundary variant="pane" fallback={<FileRowsSkeleton />}>
            <AboutSettingsView />
          </LazyBoundary>
        </SettingsBody>
      );
  }
}

async function projectTitle(project: string, signal: AbortSignal): Promise<string | null> {
  const { projects } = await API.listProjects({ signal });
  const found = projects.find((item) => item.name === project);
  return found ? getProjectDisplayName(found.title, found.name) : null;
}

/** 来源项目可能在另一个窗口被删除或改名。进入时读取标题，返回时再核对一次。 */
function SettingsBackButton() {
  const { t } = useTranslation(["common", "dashboard"]);
  const [, navigate] = useLocation();
  const search = useSearch();
  const [source] = useState(readSettingsReturnSource);
  const [title, setTitle] = useState<string | null>();
  const pending = useRef<AbortController | null>(null);

  useEffect(() => {
    if (source.kind !== "project") return;
    const controller = new AbortController();
    projectTitle(source.project, controller.signal).then(setTitle, (error: unknown) => {
      if (!isAbortError(error)) setTitle(source.project);
    });
    return () => controller.abort();
  }, [source]);

  useEffect(() => () => pending.current?.abort(), [search]);

  const goBack = async () => {
    if (source.kind !== "project" || title === null) {
      navigate(source.kind === "project" ? source.lobby : source.target);
      return;
    }
    pending.current?.abort();
    const controller = new AbortController();
    pending.current = controller;
    // 列表不可用时保留原地址，只有查明确实不存在才回大厅。
    const current = await projectTitle(source.project, controller.signal).catch(() => source.project);
    if (!controller.signal.aborted) navigate(current === null ? source.lobby : source.target);
  };

  let label = t("common:back");
  if (source.kind === "lobby" || title === null) label = t("dashboard:settings_back_lobby");
  else if (title) label = t("dashboard:settings_back_project", { title });

  return (
    <BackLink label={label} onClick={() => void goBack()}>
      <ChevronLeft aria-hidden className="size-4 shrink-0" />
    </BackLink>
  );
}

function BackLink({ label, onClick, children }: { label: string; onClick: () => void; children: ReactNode }) {
  return (
    <button
      type="button"
      title={label}
      onClick={onClick}
      className={cn(
        buttonVariants({ variant: "ghost", size: "sm" }),
        "h-9 w-full max-md:size-[44px] min-w-0 justify-center min-[1180px]:justify-start",
      )}
    >
      {children}
      <span className="sr-only min-[1180px]:not-sr-only min-[1180px]:truncate">{label}</span>
    </button>
  );
}
