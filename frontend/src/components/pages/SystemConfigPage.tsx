import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Link, useLocation, useSearch } from "wouter";
import {
  AlertTriangle,
  BarChart3,
  ChevronLeft,
  Info,
  Palette,
  Plug,
  SlidersHorizontal,
  Sparkles,
  type LucideIcon,
} from "lucide-react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";

import { API } from "@/api";
import { parseSettingsSection, SETTINGS_PAGES, settingsPageOf, settingsSectionPath, type SettingsPage, type SettingsSection } from "@/app-routes";
import { PageBody } from "@/components/shared/page-shell/PageShell";
import { readSettingsReturnSource } from "@/components/shared/page-shell/return-to";
import { buttonVariants } from "@/components/ui/button";
import { ONBOARDING_ANCHORS } from "@/onboarding/anchors";
import { useConfigStatusStore, useSectionConfigIssues } from "@/stores/config-status-store";
import { useStudioGlassScope } from "@/studio-glass";
import { isAbortError } from "@/utils/async";
import { getProjectDisplayName } from "@/utils/projects/project-display";
import { UsageRecordsSection } from "../usage/UsageRecordsSection";
import { AboutSection } from "./settings/AboutSection";
import { AgentSettingsPage } from "./settings/AgentSettingsPage";
import { AppearanceSection } from "./settings/AppearanceSection";
import { GeneralSection } from "./settings/GeneralSection";
import { ProvidersSettingsPage } from "./settings/ProvidersSettingsPage";

interface PageDef {
  labelKey: string;
  icon: LucideIcon;
  /** 导航指向的默认分区；深链可以落到同页的其他分区。 */
  section: SettingsSection;
  onboardingAnchor?: string;
}

const PAGES: Record<SettingsPage, PageDef> = {
  general: { labelKey: "settings_nav_general", icon: SlidersHorizontal, section: "general" },
  appearance: { labelKey: "settings_nav_appearance", icon: Palette, section: "appearance" },
  providers: {
    labelKey: "settings_nav_providers",
    icon: Plug,
    section: "providers",
    onboardingAnchor: ONBOARDING_ANCHORS.settingsProviders,
  },
  agent: {
    labelKey: "settings_nav_agent",
    icon: Sparkles,
    section: "arcreel-agent",
    onboardingAnchor: ONBOARDING_ANCHORS.settingsAgent,
  },
  usage: { labelKey: "settings_nav_usage", icon: BarChart3, section: "usage" },
  about: { labelKey: "settings_nav_about", icon: Info, section: "about" },
};

/**
 * 全局设置：六页导航与内容容器。供应商、Agent 两页的页体各自独立挂载，可以整页替换；
 * 页内分区与锚点都写在地址的 section 上，刷新、深链和离开拦截共用同一来源。
 */
export function SystemConfigPage() {
  useStudioGlassScope();
  const { t } = useTranslation(["common", "dashboard"]);
  const search = useSearch();
  const section = parseSettingsSection(search);
  const page = settingsPageOf(section);

  const configIssues = useSectionConfigIssues();
  const fetchConfigStatus = useConfigStatusStore((s) => s.fetch);
  useEffect(() => {
    void fetchConfigStatus();
  }, [fetchConfigStatus]);
  const issuePages = useMemo(() => new Set(configIssues.map((issue) => settingsPageOf(issue.section))), [configIssues]);

  return (
    <div className="surface-canvas flex h-dvh gap-2 overflow-hidden p-2 text-foreground">
      <nav
        aria-label={t("common:settings")}
        className="surface-island relative flex w-14 shrink-0 flex-col gap-1 overflow-y-auto p-1.5 min-[1180px]:w-56 min-[1180px]:p-2"
      >
        <SettingsBackButton />
        <div className="hidden flex-col gap-0.5 px-2 pt-2 pb-1 min-[1180px]:flex">
          <h1 className="text-base font-semibold">{t("common:settings")}</h1>
          <p className="text-xs text-muted-foreground">{t("dashboard:settings_nav_scope")}</p>
        </div>
        <ul className="flex flex-col gap-0.5 border-t border-border pt-1 min-[1180px]:border-t-0 min-[1180px]:pt-0">
          {SETTINGS_PAGES.map((id) => {
            const def = PAGES[id];
            const label = t(`dashboard:${def.labelKey}`);
            const active = id === page;
            const Icon = def.icon;
            return (
              <li key={id}>
                <Link
                  href={settingsSectionPath(def.section)}
                  onClick={active ? (event) => event.preventDefault() : undefined}
                  replace
                  aria-current={active ? "page" : undefined}
                  title={label}
                  data-onboarding={def.onboardingAnchor}
                  className={cn(
                    "relative flex min-h-9 items-center justify-center gap-2 rounded-lg text-sm transition-colors outline-none focus-visible:ring-3 focus-visible:ring-ring/50 min-[1180px]:justify-start min-[1180px]:px-2 min-[1180px]:py-1.5",
                    active ? "bg-primary/12 text-foreground" : "text-subtle-foreground hover:bg-muted hover:text-foreground",
                  )}
                >
                  <Icon aria-hidden className={cn("size-4 shrink-0", active ? "text-primary" : "text-muted-foreground")} />
                  <span className="sr-only min-[1180px]:not-sr-only min-[1180px]:min-w-0 min-[1180px]:flex-1 min-[1180px]:wrap-anywhere">
                    {label}
                  </span>
                  {issuePages.has(id) && (
                    <span
                      role="img"
                      aria-label={t("dashboard:config_incomplete")}
                      className="absolute top-1 right-1 text-warn min-[1180px]:static"
                    >
                      <AlertTriangle aria-hidden className="size-3.5" />
                    </span>
                  )}
                </Link>
              </li>
            );
          })}
        </ul>
      </nav>
      <div className="surface-island flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
        <SettingsPageContent key={page} page={page} section={section} />
      </div>
    </div>
  );
}

function SettingsPageContent({ page, section }: { page: SettingsPage; section: SettingsSection }) {
  switch (page) {
    case "general":
      return (
        <PageBody tier="constrained">
          <GeneralSection anchor={section} />
        </PageBody>
      );
    case "appearance":
      return (
        <PageBody tier="constrained">
          <AppearanceSection />
        </PageBody>
      );
    case "providers":
      return <ProvidersSettingsPage section={section} />;
    case "agent":
      return <AgentSettingsPage section={section} />;
    case "usage":
      return (
        <PageBody tier="full">
          <UsageRecordsSection />
        </PageBody>
      );
    case "about":
      return (
        <PageBody tier="constrained">
          <AboutSection />
        </PageBody>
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
        "h-9 w-full min-w-0 justify-center min-[1180px]:justify-start",
      )}
    >
      {children}
      <span className="sr-only min-[1180px]:not-sr-only min-[1180px]:truncate">{label}</span>
    </button>
  );
}
