import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Clapperboard, Loader2, Plus, Upload } from "lucide-react";
import { useTranslation } from "react-i18next";
import { API } from "@/api";
import { PageShell } from "@/components/shared/page-shell/PageShell";
import { Button } from "@/components/ui/button";
import { Empty, EmptyContent, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle } from "@/components/ui/empty";
import { OnboardingDemoCard } from "@/onboarding/OnboardingDemoCard";
import { useAppStore } from "@/stores/app-store";
import { useOnboardingStore } from "@/stores/onboarding-store";
import { type RefreshProjectResult, useProjectsStore } from "@/stores/projects-store";
import { errMsg } from "@/utils/async";
import type { ProjectSummary } from "@/types";
import { CreateProjectModal } from "./CreateProjectModal";
import { LobbyHeader } from "./lobby/LobbyHeader";
import { LobbyToolbar } from "./lobby/LobbyToolbar";
import { ProjectCard, type ProjectCardActions, type ProjectOperation } from "./lobby/ProjectCard";
import { DeletedProjectsDialog } from "./lobby/DeletedProjectsDialog";
import { DeleteProjectDialog, RenameProjectDialog } from "./lobby/ProjectDialogs";
import { LOBBY_FILTERS, asProjectStatus, matchesFilter, projectState, type LobbyFilter } from "./lobby/lobby-projects";
import { useProjectExport } from "@/components/layout/useProjectExport";
import { useProjectImport } from "./lobby/useProjectImport";

function useLobbyProjects() {
  const { t } = useTranslation("dashboard");
  const { projects, projectsLoading, setProjects, setProjectsLoading } = useProjectsStore();
  const [refreshEpoch, setRefreshEpoch] = useState(0);
  const controllerRef = useRef<AbortController | null>(null);

  const load = useCallback(
    async (quiet: boolean): Promise<RefreshProjectResult> => {
      controllerRef.current?.abort();
      const controller = new AbortController();
      controllerRef.current = controller;
      if (!quiet) setProjectsLoading(true);
      try {
        const res = await API.listProjects({ signal: controller.signal });
        if (controller.signal.aborted) return "cancelled";
        setProjects(res.projects);
        setRefreshEpoch((value) => value + 1);
        return "success";
      } catch (err) {
        if (controller.signal.aborted) return "cancelled";
        useAppStore.getState().pushToast(t("lobby_load_failed", { message: errMsg(err) }), "error");
        return "failed";
      } finally {
        if (!controller.signal.aborted) setProjectsLoading(false);
      }
    },
    [setProjects, setProjectsLoading, t],
  );

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- 首次加载同步显示加载态，刷新序号仅在列表请求成功后递增
    void load(false);
    return () => controllerRef.current?.abort();
  }, [load]);

  const reload = useCallback(() => void load(true), [load]);
  const reloadSettled = useCallback(() => load(true), [load]);
  return { projects, loading: projectsLoading, reload, reloadSettled, refreshEpoch };
}

export function ProjectsPage() {
  const { t } = useTranslation("dashboard");
  const { projects, loading, reload, reloadSettled, refreshEpoch } = useLobbyProjects();
  const showCreateModal = useProjectsStore((s) => s.showCreateModal);
  const setShowCreateModal = useProjectsStore((s) => s.setShowCreateModal);
  const tourActive = useOnboardingStore((s) => s.active);
  const [filter, setFilter] = useState<LobbyFilter>("all");
  const [query, setQuery] = useState("");
  const [renaming, setRenaming] = useState<ProjectSummary | null>(null);
  const [deleting, setDeleting] = useState<ProjectSummary | null>(null);
  const [showDeleted, setShowDeleted] = useState(false);
  const projectImport = useProjectImport({ onImported: reload });
  const projectExport = useProjectExport();
  const exportTarget = useRef<string | null>(null);
  const [operations, setOperations] = useState(() => new Map<string, ProjectOperation>());
  const activeOperations = useRef(operations);

  function startOperation(name: string, operation: ProjectOperation) {
    if (activeOperations.current.has(name)) return false;
    const next = new Map(activeOperations.current).set(name, operation);
    activeOperations.current = next;
    setOperations(next);
    return true;
  }

  function finishOperation(name: string) {
    const next = new Map(activeOperations.current);
    next.delete(name);
    activeOperations.current = next;
    setOperations(next);
  }

  const counts = useMemo(() => {
    const out: Record<LobbyFilter, number> = { all: 0, in_progress: 0, not_started: 0, completed: 0, repair: 0 };
    for (const project of projects) {
      const state = projectState(asProjectStatus(project.status));
      for (const key of LOBBY_FILTERS) if (matchesFilter(state, key)) out[key] += 1;
    }
    return out;
  }, [projects]);

  const shown = useMemo(() => {
    const q = query.trim().toLowerCase();
    return projects.filter(
      (project) =>
        matchesFilter(projectState(asProjectStatus(project.status)), filter) &&
        (!q || `${project.title} ${project.name}`.toLowerCase().includes(q)),
    );
  }, [projects, filter, query]);

  const openCreate = () => setShowCreateModal(true);
  const actions: ProjectCardActions = {
    onRename: (project) => {
      if (!activeOperations.current.has(project.name)) setRenaming(project);
    },
    onExport: (project) => {
      if (activeOperations.current.has(project.name)) return;
      exportTarget.current = project.name;
      projectExport.open(project.name);
    },
    onDelete: (project) => {
      if (!activeOperations.current.has(project.name)) setDeleting(project);
    },
    onStartRetry: (name) => {
      if (projectExport.isExporting(name) || !startOperation(name, "retry")) return false;
      if (exportTarget.current === name) projectExport.close();
      return true;
    },
    onFinish: finishOperation,
    onRepaired: reloadSettled,
  };

  let content;
  if (loading) {
    content = (
      <div role="status" className="flex items-center justify-center gap-2 py-20 text-sm text-muted-foreground">
        <Loader2 aria-hidden className="size-5 animate-spin text-primary" />
        {t("loading_projects")}
      </div>
    );
  } else if (projects.length === 0) {
    content = (
      <Empty>
        <EmptyHeader>
          <EmptyMedia variant="icon">
            <Clapperboard aria-hidden />
          </EmptyMedia>
          <EmptyTitle>{t("lobby_empty_title")}</EmptyTitle>
          <EmptyDescription>{t("lobby_empty_desc")}</EmptyDescription>
        </EmptyHeader>
        <EmptyContent className="flex-row justify-center">
          <Button onClick={openCreate}>
            <Plus aria-hidden data-icon="inline-start" />
            {t("lobby_new_project")}
          </Button>
          <Button variant="outline" disabled={projectImport.importing} onClick={projectImport.openPicker}>
            {projectImport.importing ? (
              <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" />
            ) : (
              <Upload aria-hidden data-icon="inline-start" />
            )}
            {t("import_zip")}
          </Button>
        </EmptyContent>
      </Empty>
    );
  } else {
    content = (
      <>
        <LobbyToolbar filter={filter} onFilterChange={setFilter} counts={counts} />
        {shown.length === 0 ? (
          <Empty>
            <EmptyHeader>
              <EmptyTitle>{t("lobby_no_filter_match")}</EmptyTitle>
              <EmptyDescription>{t("lobby_no_filter_match_hint")}</EmptyDescription>
            </EmptyHeader>
            <EmptyContent>
              <Button
                variant="outline"
                onClick={() => {
                  setFilter("all");
                  setQuery("");
                }}
              >
                {t("lobby_clear_filters")}
              </Button>
            </EmptyContent>
          </Empty>
        ) : (
          <ul
            aria-label={t("lobby_projects_label")}
            className="grid grid-cols-[repeat(auto-fill,minmax(min(280px,100%),1fr))] gap-4 pt-5"
          >
            {shown.map((project) => (
              <li key={project.name} className="flex min-w-0 flex-col">
                <ProjectCard
                  project={project}
                  actions={actions}
                  operation={operations.get(project.name)}
                  exporting={projectExport.exportingProjects.has(project.name)}
                  refreshEpoch={refreshEpoch}
                />
              </li>
            ))}
          </ul>
        )}
      </>
    );
  }

  return (
    <PageShell
      tier="full"
      header={
        <LobbyHeader
          query={query}
          onQueryChange={setQuery}
          onCreate={openCreate}
          onImport={projectImport.openPicker}
          importing={projectImport.importing}
          onOpenDeleted={() => setShowDeleted(true)}
        />
      }
    >
      <h1 className="pb-4 text-xl font-medium">{t("lobby_heading")}</h1>
      {tourActive && <OnboardingDemoCard />}
      {content}

      {projectImport.element}
      {projectExport.element}
      <RenameProjectDialog
        project={renaming}
        operation={renaming ? operations.get(renaming.name) : undefined}
        onStart={(name) => startOperation(name, "rename")}
        onFinish={finishOperation}
        onClose={() => setRenaming(null)}
        onDone={reload}
      />
      <DeleteProjectDialog
        project={deleting}
        operation={deleting ? operations.get(deleting.name) : undefined}
        onStart={(name) => startOperation(name, "delete")}
        onFinish={finishOperation}
        onClose={() => setDeleting(null)}
        onDone={reload}
      />
      <DeletedProjectsDialog open={showDeleted} onClose={() => setShowDeleted(false)} onRestored={reloadSettled} />
      {showCreateModal && <CreateProjectModal />}
    </PageShell>
  );
}
