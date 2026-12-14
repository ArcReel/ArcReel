import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { useParams, useSearch } from "wouter";
import { useTranslation } from "react-i18next";
import { AlertCircle, Brain, Film, FolderTree, Loader2, Mic, Palette, SlidersHorizontal, type LucideIcon } from "lucide-react";

import { API } from "@/api";
import { parseProjectSettingsTab, projectSettingsPath, type ProjectSettingsTab } from "@/app-routes";
import { Alert, AlertAction, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { ProjectMemoryFiles } from "@/components/agent-memory/ProjectMemoryFiles";
import { SaveBar } from "@/components/shared/edit-unit/SaveBar";
import { LazyBoundary } from "@/components/shared/LazyBoundary";
import { PageHeader } from "@/components/shared/page-shell/PageHeader";
import { PageShell, PageShellFooter, type ContainerTier } from "@/components/shared/page-shell/PageShell";
import { PageSidebar, type PageSidebarGroup } from "@/components/shared/page-shell/PageSidebar";
import { useProjectSettingsReturn } from "@/components/shared/page-shell/return-to";
import { useAppStore } from "@/stores/app-store";
import { errMsg, voidCall } from "@/utils/async";
import { lazyNamed } from "@/utils/lazy-component";
import { getProjectDisplayName } from "@/utils/projects/project-display";

import { AgentProfileStatusRow } from "./project-settings/AgentProfileStatusRow";
import { deriveForm, isFormTab, type ProjectSettingsForm } from "./project-settings/project-settings-form";
import { TabHeader } from "./project-settings/SettingsBlock";
import {
  loadProjectSettingsContext,
  projectSettingsFacts,
  useProjectSettingsEditor,
  type ProjectSettingsContext,
  type ProjectSettingsFacts,
} from "./project-settings/useProjectSettingsEditor";

const ProjectFilesView = lazyNamed(() => import("./project-settings/files/FileView"), "FileView");

const TABS: Record<ProjectSettingsTab, { labelKey: string; icon: LucideIcon }> = {
  basics: { labelKey: "project_settings_tab_basics", icon: SlidersHorizontal },
  style: { labelKey: "project_settings_tab_style", icon: Palette },
  models: { labelKey: "project_settings_tab_models", icon: Film },
  voice: { labelKey: "project_settings_tab_voice", icon: Mic },
  memory: { labelKey: "agent_memory_project_title", icon: Brain },
  files: { labelKey: "project_settings_tab_files", icon: FolderTree },
};

const TAB_GROUPS: { id: string; labelKey?: string; tabs: ProjectSettingsTab[] }[] = [
  { id: "project", labelKey: "project_settings_group_project", tabs: ["basics", "style", "models", "voice"] },
  { id: "agent", labelKey: "project_settings_group_agent", tabs: ["memory"] },
  { id: "files", tabs: ["files"] },
];

const parseTab = parseProjectSettingsTab;

interface LoadedSettings {
  context: ProjectSettingsContext;
  source: ProjectSettingsForm;
  title: string;
  facts: ProjectSettingsFacts;
}

async function loadSettings(projectName: string, signal: AbortSignal): Promise<LoadedSettings> {
  const [context, projectRes] = await Promise.all([
    loadProjectSettingsContext(signal),
    API.getWorkspace(projectName, { signal }),
  ]);
  const project = projectRes.project as unknown as Record<string, unknown>;
  return {
    context,
    source: deriveForm(projectRes.project, projectName, context.globals, projectRes.asset_fingerprints ?? null),
    title: typeof project.title === "string" ? project.title : "",
    facts: projectSettingsFacts(projectRes.project),
  };
}

export function ProjectSettingsPage() {
  const params = useParams<{ projectName: string }>();
  const projectName = params.projectName || "";
  return <ProjectSettingsView key={projectName} projectName={projectName} />;
}

function ProjectSettingsView({ projectName }: { projectName: string }) {
  const { t } = useTranslation("dashboard");
  const filesTab = parseTab(useSearch()) === "files";
  const [loaded, setLoaded] = useState<LoadedSettings | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [loadCount, setLoadCount] = useState(0);
  const [previousFilesTab, setPreviousFilesTab] = useState(filesTab);

  if (filesTab !== previousFilesTab) {
    setPreviousFilesTab(filesTab);
    if (!filesTab) {
      setLoaded(null);
      setLoadError(null);
    }
  }

  // react-doctor-disable-next-line react-doctor/no-set-state-after-await-in-effect -- await 后的写入都先检查 controller.signal.aborted，cleanup 中 abort 作废上一轮
  useEffect(() => {
    if (filesTab) return;
    const controller = new AbortController();
    voidCall(
      (async () => {
        try {
          const next = await loadSettings(projectName, controller.signal);
          if (controller.signal.aborted) return;
          setLoaded(next);
        } catch (error) {
          if (controller.signal.aborted) return;
          setLoadError(errMsg(error));
        }
      })(),
    );
    return () => controller.abort();
  }, [projectName, loadCount, filesTab]);

  if (filesTab) {
    return (
      <SettingsShell projectName={projectName} title={loaded ? projectTitle(loaded, t) : undefined} tier="bleed">
        <LazyBoundary variant="pane">
          <ProjectFilesView projectName={projectName} />
        </LazyBoundary>
      </SettingsShell>
    );
  }

  if (loaded) return <LoadedProjectSettings projectName={projectName} loaded={loaded} />;

  return (
    <SettingsShell projectName={projectName}>
      {loadError ? (
        <Alert variant="destructive">
          <AlertCircle aria-hidden />
          <AlertDescription>{t("project_settings_load_failed", { message: loadError })}</AlertDescription>
          <AlertAction>
            <Button
              variant="outline"
              size="xs"
              onClick={() => {
                setLoadError(null);
                setLoadCount((count) => count + 1);
              }}
            >
              {t("common:retry")}
            </Button>
          </AlertAction>
        </Alert>
      ) : (
        <p className="flex items-center gap-2 text-sm text-muted-foreground">
          <Loader2 aria-hidden className="size-4 animate-spin" />
          {t("common:loading")}
        </p>
      )}
    </SettingsShell>
  );
}

function projectTitle(loaded: LoadedSettings, t: (key: string) => string) {
  return getProjectDisplayName(loaded.title, t("untitled_project"));
}

function SettingsShell({
  projectName,
  title,
  badges,
  tier = "constrained",
  children,
}: {
  projectName: string;
  title?: string;
  badges?: Partial<Record<ProjectSettingsTab, ReactNode>>;
  tier?: ContainerTier;
  children: ReactNode;
}) {
  const { t } = useTranslation(["dashboard", "common"]);
  const goBack = useProjectSettingsReturn(projectName);
  const tab = parseTab(useSearch());

  const groups = useMemo<PageSidebarGroup[]>(
    () =>
      TAB_GROUPS.map((group) => ({
        id: group.id,
        label: group.labelKey ? t(group.labelKey) : undefined,
        items: group.tabs.map((id) => ({
          id,
          label: t(TABS[id].labelKey),
          icon: TABS[id].icon,
          href: projectSettingsPath(projectName, id),
          badge: badges?.[id],
        })),
      })),
    [t, projectName, badges],
  );

  return (
    <PageShell
      header={
        <PageHeader
          back={{
            label: t("common:back"),
            onClick: goBack,
          }}
          title={t("project_settings")}
          subtitle={title}
        />
      }
      sidebar={<PageSidebar label={t("project_settings")} groups={groups} activeId={tab} replace />}
      tier={tier}
    >
      {children}
    </PageShell>
  );
}

function TabBadge({ overrides, dirty }: { overrides?: number; dirty: boolean }) {
  const { t } = useTranslation("common");
  if (!overrides && !dirty) return undefined;
  return (
    <span className="flex shrink-0 items-center gap-1.5">
      {!!overrides && (
        <span className="text-xs text-muted-foreground tabular-nums">
          {t("dashboard:project_settings_overrides_badge", { count: overrides })}
        </span>
      )}
      {dirty && <span role="img" aria-label={t("unsaved_changes")} className="size-1.5 rounded-full bg-warn" />}
    </span>
  );
}

function LoadedProjectSettings({ projectName, loaded }: { projectName: string; loaded: LoadedSettings }) {
  const { t } = useTranslation("dashboard");
  const tab = parseTab(useSearch());

  const allowNavigation = useCallback(
    (to: string) => {
      const url = new URL(to, "http://project-settings.invalid");
      const here = new URL(projectSettingsPath(projectName), "http://project-settings.invalid");
      return (
        decodeURIComponent(url.pathname).toLowerCase() === decodeURIComponent(here.pathname).toLowerCase() &&
        isFormTab(parseTab(url.search))
      );
    },
    [projectName],
  );

  const [source, setSource] = useState(loaded.source);
  const refresh = useCallback(async () => {
    try {
      const workspace = await API.getWorkspace(projectName);
      const next = deriveForm(workspace.project, projectName, loaded.context.globals, workspace.asset_fingerprints ?? null);
      setSource(next);
      return next.story;
    } catch (error) {
      useAppStore.getState().pushToast(t("project_settings_load_failed", { message: errMsg(error) }), "warning");
      return null;
    }
  }, [projectName, loaded.context.globals, t]);
  const editor = useProjectSettingsEditor({
    projectName,
    context: loaded.context,
    facts: loaded.facts,
    source,
    refresh,
    allowNavigation,
  });
  const badges = {
    basics: <TabBadge dirty={editor.dirty("basics")} />,
    style: <TabBadge dirty={editor.dirty("style")} />,
    models: <TabBadge overrides={editor.overrides} dirty={editor.dirty("models")} />,
    voice: <TabBadge dirty={editor.dirty("voice")} />,
  };

  let content: ReactNode = null;
  if (isFormTab(tab)) content = editor.render(tab);
  else if (tab === "memory")
    content = (
      <div className="flex flex-col gap-6">
        <AgentProfileStatusRow projectName={projectName} />
        <TabHeader title={t("agent_memory_project_title")} description={t("agent_memory_project_desc")} />
        <ProjectMemoryFiles projectName={projectName} />
      </div>
    );

  return (
    <SettingsShell projectName={projectName} title={projectTitle(loaded, t)} badges={badges}>
      {content}
      {isFormTab(tab) && (
        <PageShellFooter>
          <SaveBar unit={editor.unit} />
        </PageShellFooter>
      )}
    </SettingsShell>
  );
}
