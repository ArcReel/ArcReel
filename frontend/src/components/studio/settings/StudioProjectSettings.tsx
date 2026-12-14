import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { AlertCircle, Brain, Film, FolderTree, Loader2, Mic, Palette, SlidersHorizontal, type LucideIcon } from "lucide-react";
import { cn } from "cn";

import { refreshAfterWrite } from "@/components/canvas/shared/refreshAfterWrite";
import { ProjectMemoryFiles } from "@/components/agent-memory/ProjectMemoryFiles";
import { AgentProfileStatusRow } from "@/components/pages/project-settings/AgentProfileStatusRow";
import { deriveForm, isFormTab } from "@/components/pages/project-settings/project-settings-form";
import { TabHeader } from "@/components/pages/project-settings/SettingsBlock";
import {
  loadProjectSettingsContext,
  projectSettingsFacts,
  useProjectSettingsEditor,
  type ProjectSettingsContext,
} from "@/components/pages/project-settings/useProjectSettingsEditor";
import { SaveBar } from "@/components/shared/edit-unit/SaveBar";
import { Alert, AlertAction, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { useProjectsStore } from "@/stores/projects-store";
import type { ProjectData } from "@/types";
import { errMsg, voidCall } from "@/utils/async";

import { useStudio, useStudioProject } from "../studio-context";
import { buildStudioPath } from "../studio-location";
import { StudioProjectFiles } from "./StudioProjectFiles";

/** 项目设置六部分。生成方式在「基础」里只读；项目级 MCP 不在这里（见全局设置的 Agent 页）。 */
const STUDIO_SETTINGS_TABS = ["basics", "style", "models", "voice", "memory", "files"] as const;
type StudioSettingsTab = (typeof STUDIO_SETTINGS_TABS)[number];

function studioSettingsTab(value: string | null): StudioSettingsTab {
  return STUDIO_SETTINGS_TABS.find((tab) => tab === value) ?? (value === "agent" ? "memory" : "basics");
}

const TABS: Record<StudioSettingsTab, { labelKey: string; icon: LucideIcon }> = {
  basics: { labelKey: "project_settings_tab_basics", icon: SlidersHorizontal },
  style: { labelKey: "project_settings_tab_style", icon: Palette },
  models: { labelKey: "project_settings_tab_models", icon: Film },
  voice: { labelKey: "project_settings_tab_voice", icon: Mic },
  memory: { labelKey: "agent_memory_project_title", icon: Brain },
  files: { labelKey: "project_settings_tab_files", icon: FolderTree },
};

/** 新工作台的项目设置：保留侧栏，地址 /settings?tab= 决定分页。挂载方按项目重建，避免把上个项目的输入带过来。 */
export function StudioProjectSettings() {
  const { t } = useTranslation(["dashboard", "common"]);
  const project = useStudioProject();
  const [context, setContext] = useState<ProjectSettingsContext | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);

  // react-doctor-disable-next-line react-doctor/no-set-state-after-await-in-effect -- await 后先检查 signal，cleanup 中 abort 作废上一轮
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
  return (
    <SettingsFrame nav={null}>
      <div className="p-6">
        {error ? (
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
        ) : (
          <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
            <Loader2 aria-hidden className="size-4 animate-spin" />
            {t("common:loading")}
          </p>
        )}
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
  const editor = useProjectSettingsEditor({ projectName, context, facts, source, allowNavigation, refresh });

  let content: ReactNode;
  if (isFormTab(tab)) {
    content = <Scroll>{editor.render(tab)}</Scroll>;
  } else if (tab === "memory") {
    content = (
      <Scroll>
        <div className="flex flex-col gap-6">
          <AgentProfileStatusRow projectName={projectName} />
          <TabHeader title={t("agent_memory_project_title")} description={t("agent_memory_project_desc")} />
          <ProjectMemoryFiles
            projectName={projectName}
            pageHref={buildStudioPath({ ...location, view: "settings", settingsTab: "memory" })}
          />
        </div>
      </Scroll>
    );
  } else {
    content = <StudioProjectFiles />;
  }

  const showSaveBar = isFormTab(tab) || (tab === "files" && editor.unit.dirty);
  const nav = (
    <nav
      aria-label={t("studio_project_settings")}
      className="relative flex min-w-0 gap-0.5 overflow-x-auto @3xl/settings:flex-col @3xl/settings:overflow-visible"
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
            onClick={() => go({ ...location, settingsTab: id }, { replace: true })}
            className={cn(
              "flex min-h-9 shrink-0 items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-sm whitespace-nowrap transition-colors outline-none",
              "hover:bg-muted focus-visible:ring-3 focus-visible:ring-ring/50",
              current ? "bg-primary/12 font-medium text-foreground" : "text-subtle-foreground",
            )}
          >
            <Icon aria-hidden className="size-4 shrink-0" />
            <span className="flex min-w-0 flex-1 flex-wrap items-center justify-between gap-x-2 @3xl/settings:whitespace-normal">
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
      {showSaveBar ? (
        <div className="shrink-0 border-t border-border px-6 py-3">
          <SaveBar unit={editor.unit} />
        </div>
      ) : null}
    </SettingsFrame>
  );
}

/** 导航岛与内容岛。窄于约 760px 时导航收为内容上方的一行，同一组按钮只渲染一次。 */
function SettingsFrame({ nav, children }: { nav: ReactNode; children: ReactNode }) {
  const { t } = useTranslation("dashboard");
  return (
    <div className="@container/settings flex min-h-0 min-w-0 flex-1 flex-col">
      <div className="grid min-h-0 flex-1 grid-cols-1 grid-rows-[auto_minmax(0,1fr)] gap-(--studio-gap) @3xl/settings:grid-cols-[13rem_minmax(0,1fr)] @3xl/settings:grid-rows-1">
        <aside className="surface-island relative flex min-w-0 flex-col gap-2 p-2 @3xl/settings:min-h-0 @3xl/settings:overflow-y-auto">
          <div className="hidden flex-col gap-0.5 px-2.5 pt-2 pb-1 @3xl/settings:flex">
            <span className="text-xs text-muted-foreground">{t("project_settings_scope_hint")}</span>
          </div>
          {nav}
        </aside>
        <main data-testid="studio-stage" className="surface-island flex min-h-0 min-w-0 flex-col overflow-hidden">
          {children}
        </main>
      </div>
    </div>
  );
}

function Scroll({ children }: { children: ReactNode }) {
  return (
    <div className="relative min-h-0 flex-1 overflow-y-auto p-6">
      <div className="max-w-190">{children}</div>
    </div>
  );
}
