import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { AlertCircle, Brain, Zap, Film, FolderTree, Mic, Palette, SlidersHorizontal, type LucideIcon } from "lucide-react";
import { cn } from "cn";

import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import { PROJECT_SETTINGS_TABS as STUDIO_SETTINGS_TABS } from "@/app-routes";
import { LazyBoundary } from "@/components/shared/LazyBoundary";
import { lazyNamed } from "@/utils/lazy-component";
import { SettingsFrame } from "../shared/SettingsFrame";
import { FileRowsSkeleton, ProjectSettingsSkeleton } from "../shared/StudioSkeleton";
import { deriveForm, isFormTab } from "./model/project-settings-form";
import {
  loadProjectSettingsContext,
  projectSettingsFacts,
  useProjectSettingsEditor,
  type ProjectSettingsContext,
} from "./useProjectSettingsEditor";
import { ShotPresence } from "../shots/ShotPresence";
import { SaveBar } from "@/components/shared/edit-unit/SaveBar";
import { Alert, AlertAction, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { useProjectsStore } from "@/stores/projects-store";
import type { ProjectData } from "@/types";
import { errMsg, voidCall } from "@/utils/async";

import { useStudio, useStudioProject } from "../studio-context";
import { buildStudioPath } from "../studio-location";

const SkillWorkspace = lazyNamed(() => import("../shared/skills/SkillWorkspace"), "SkillWorkspace");
const ProjectMemoryCard = lazyNamed(() => import("./ProjectMemoryCard"), "ProjectMemoryCard");
const StudioProjectFiles = lazyNamed(() => import("./StudioProjectFiles"), "StudioProjectFiles");

function preloadProjectSettingsTab(tab: StudioSettingsTab) {
  if (tab === "skills") SkillWorkspace.preload();
  else if (tab === "memory") ProjectMemoryCard.preload();
  else if (tab === "files") StudioProjectFiles.preload();
}

type StudioSettingsTab = (typeof STUDIO_SETTINGS_TABS)[number];

function studioSettingsTab(value: string | null): StudioSettingsTab {
  return STUDIO_SETTINGS_TABS.find((tab) => tab === value) ?? "basics";
}

const TABS: Record<StudioSettingsTab, { labelKey: string; icon: LucideIcon }> = {
  basics: { labelKey: "project_settings_tab_basics", icon: SlidersHorizontal },
  style: { labelKey: "project_settings_tab_style", icon: Palette },
  models: { labelKey: "project_settings_tab_models", icon: Film },
  voice: { labelKey: "project_settings_tab_voice", icon: Mic },
  memory: { labelKey: "agent_memory_project_title", icon: Brain },
  skills: { labelKey: "settings_agent_skills", icon: Zap },
  files: { labelKey: "project_settings_tab_files", icon: FolderTree },
};

/** 新工作台的项目设置：保留侧栏，地址 /settings?tab= 决定分页。挂载方按项目重建，避免把上个项目的输入带过来。 */
export default function StudioProjectSettings() {
  const { t } = useTranslation(["dashboard", "common"]);
  const project = useStudioProject();
  const [context, setContext] = useState<ProjectSettingsContext | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    voidCall(
      (async () => {
        try {
          const next = await loadProjectSettingsContext(controller.signal);
          if (!controller.signal.aborted) setContext(next);
        } catch (err) {
          if (!controller.signal.aborted) setError(errMsg(err));
        }
      })(),
    );
    return () => controller.abort();
  }, [attempt]);

  if (context && project) return <LoadedSettings context={context} project={project} />;
  if (!error) return <ProjectSettingsSkeleton />;
  return (
    <SettingsFrame nav={null}>
      <div className="p-6">
        <Alert variant="destructive">
          <AlertCircle aria-hidden />
          <AlertDescription>{t("project_settings_load_failed", { message: error })}</AlertDescription>
          <AlertAction>
            <Button
              variant="outline"
              size="xs"
              onClick={() => {
                setError(null);
                setAttempt((count) => count + 1);
              }}
            >
              {t("common:retry")}
            </Button>
          </AlertAction>
        </Alert>
      </div>
    </SettingsFrame>
  );
}

function LoadedSettings({ context, project }: { context: ProjectSettingsContext; project: ProjectData }) {
  const { t } = useTranslation("dashboard");
  const { location, go } = useStudio();
  const projectName = location.project;
  const tab = studioSettingsTab(location.settingsTab);
  const fingerprints = useProjectsStore((s) => s.assetFingerprints);

  // 设定来自工作台的项目投影：别处保存后随项目事件刷新，未改动时直接接上，有改动时提示。
  const source = useMemo(
    () => deriveForm(project, projectName, context.globals, fingerprints),
    [project, projectName, context.globals, fingerprints],
  );
  const facts = useMemo(() => projectSettingsFacts(project), [project]);
  const settingsPath = buildStudioPath({ ...location, view: "settings", settingsTab: null, session: null, approvalId: null });
  const allowNavigation = useCallback(
    (to: string) => {
      const target = new URL(to, "http://studio.invalid").pathname;
      const here = new URL(settingsPath, "http://studio.invalid").pathname;
      return decodeURIComponent(target) === decodeURIComponent(here);
    },
    [settingsPath],
  );
  const refresh = useCallback(async () => {
    if ((await refreshAfterWrite(projectName, t)) !== "success") return null;
    const { currentProjectName, currentProjectData, assetFingerprints } = useProjectsStore.getState();
    if (currentProjectName !== projectName || !currentProjectData) return null;
    return deriveForm(currentProjectData, projectName, context.globals, assetFingerprints);
  }, [projectName, context.globals, t]);
  const onOpenModelsTab = useCallback(
    () => go({ ...location, settingsTab: "models" }, { replace: true }),
    [go, location],
  );
  const editor = useProjectSettingsEditor({
    projectName,
    context,
    facts,
    source,
    allowNavigation,
    refresh,
    onOpenModelsTab,
  });

  let content: ReactNode;
  if (isFormTab(tab)) {
    content = <Scroll>{editor.render(tab)}</Scroll>;
  } else if (tab === "skills") {
    content = <Scroll><LazyBoundary variant="pane" fallback={<FileRowsSkeleton />}><SkillWorkspace key={projectName} project={projectName} /></LazyBoundary></Scroll>;
  } else if (tab === "memory") {
    content = (
      <Scroll>
        <div className="flex flex-col gap-3">
          <LazyBoundary variant="pane" fallback={<FileRowsSkeleton />}><ProjectMemoryCard projectName={projectName} /></LazyBoundary>
        </div>
      </Scroll>
    );
  } else {
    content = <LazyBoundary variant="pane" fallback={<FileRowsSkeleton />}><StudioProjectFiles /></LazyBoundary>;
  }

  const nav = (
    <nav
      aria-label={t("studio_project_settings")}
      className="relative flex min-w-0 gap-0.5 overflow-x-auto max-md:flex-wrap max-md:overflow-visible md:@3xl/settings:flex-col @3xl/settings:overflow-visible"
    >
      {STUDIO_SETTINGS_TABS.map((id) => {
        const Icon = TABS[id].icon;
        const current = id === tab;
        const dirty = isFormTab(id) && editor.dirty(id);
        const overrides = id === "models" ? editor.overrides : 0;
        return (
          <button
            key={id}
            type="button"
            aria-current={current ? "page" : undefined}
            onPointerEnter={() => preloadProjectSettingsTab(id)}
            onFocus={() => preloadProjectSettingsTab(id)}
            onClick={() => go({ ...location, settingsTab: id }, { replace: true })}
            className={cn(
              "flex min-h-9 max-md:min-h-11 max-md:grow max-md:basis-[23%] max-md:justify-center max-md:gap-1 max-md:px-2 max-md:whitespace-normal shrink-0 items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-sm whitespace-nowrap transition-colors outline-none",
              "hover:bg-muted focus-visible:ring-3 focus-visible:ring-ring/50",
              current ? "bg-primary/12 font-medium text-foreground" : "text-subtle-foreground",
            )}
          >
            <Icon aria-hidden className="size-4 shrink-0" />
            <span className="flex min-w-0 flex-1 flex-wrap items-center justify-between gap-x-2 max-md:flex-initial @3xl/settings:whitespace-normal">
              <span>{t(TABS[id].labelKey)}</span>
              {overrides > 0 ? (
                <span className="text-xs text-muted-foreground tabular-nums">
                  {t("project_settings_overrides_badge", { count: overrides })}
                </span>
              ) : null}
            </span>
            {dirty ? <span role="img" aria-label={t("common:unsaved_changes")} className="size-1.5 shrink-0 rounded-full bg-warn" /> : null}
          </button>
        );
      })}
    </nav>
  );

  return (
    <SettingsFrame nav={nav}>
      {content}
      <span role="status" className="sr-only">{editor.unit.status === "saved" && t("common:save_status_saved")}</span>
      <ShotPresence className="sg-save-bar shrink-0">
        {editor.unit.dirty && (
          <div className="glass-surface rounded-2xl px-5 py-3 max-md:px-3">
            {editor.unit.externallyUpdated && editor.unit.status === "error" && (
              <Button variant="link" size="sm" onClick={editor.unit.discard}>{t("common:adopt_new_content")}</Button>
            )}
            <SaveBar unit={editor.unit} />
          </div>
        )}
      </ShotPresence>
    </SettingsFrame>
  );
}

function Scroll({ children }: { children: ReactNode }) {
  return (
    <div className="relative min-h-0 flex-1 overflow-y-auto [scrollbar-gutter:stable]">
      <div className="mx-auto max-w-3xl">{children}</div>
    </div>
  );
}
