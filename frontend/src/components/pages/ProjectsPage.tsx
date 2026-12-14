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
import { CreateProjectModal } from "./CreateProjectModal";
import { LobbyHeader } from "./lobby/LobbyHeader";
import { LobbyToolbar } from "./lobby/LobbyToolbar";
import { ProjectCard } from "./lobby/ProjectCard";
import { DeletedProjectsDialog } from "./lobby/DeletedProjectsDialog";
import { LOBBY_FILTERS, asProjectStatus, matchesFilter, projectState, type LobbyFilter } from "./lobby/lobby-projects";
import { useProjectCardActions } from "./lobby/useProjectCardActions";
import { invalidateProjectList, subscribeProjectList } from "./lobby/list-refresh";
import { useProjectImport } from "./lobby/useProjectImport";

function useLobbyProjects() {
  const { t } = useTranslation("dashboard");
  const { projects, projectsLoading, setProjects, setProjectsLoading } = useProjectsStore();
  const [error, setError] = useState<string | null>(null);
  const [refreshEpoch, setRefreshEpoch] = useState(0);
  const controllerRef = useRef<AbortController | null>(null);

  const load = useCallback(
    async (mode: "initial" | "refresh" | "repair"): Promise<RefreshProjectResult> => {
      controllerRef.current?.abort();
      const controller = new AbortController();
      controllerRef.current = controller;
      if (mode === "initial") setProjectsLoading(true);
      try {
        const res = await API.listProjects({ signal: controller.signal });
        if (controller.signal.aborted) return "cancelled";
        setError(null);
        setProjects(res.projects);
        setRefreshEpoch((value) => value + 1);
        return "success";
      } catch (err) {
        if (controller.signal.aborted) return "cancelled";
        const message = t("lobby_load_failed", { message: errMsg(err) });
        if (mode !== "repair") setError(message);
        if (mode !== "refresh") useAppStore.getState().pushToast(message, "error");
        return "failed";
      } finally {
        if (!controller.signal.aborted) setProjectsLoading(false);
      }
    },
    [setProjects, setProjectsLoading, t],
  );

  useEffect(() => {
    const unsubscribe = subscribeProjectList(() => load("refresh"));
    // eslint-disable-next-line react-hooks/set-state-in-effect -- 首次加载同步显示加载态，刷新序号仅在列表请求成功后递增
    void load("initial");
    return () => {
      unsubscribe();
      controllerRef.current?.abort();
    };
  }, [load]);

  return { projects, loading: projectsLoading, error, refreshEpoch, reloadSettled: () => load("repair") };
}

export function ProjectsPage() {
  const { t } = useTranslation("dashboard");
  const { projects, loading, error, reloadSettled, refreshEpoch } = useLobbyProjects();
  const showCreateModal = useProjectsStore((s) => s.showCreateModal);
  const setShowCreateModal = useProjectsStore((s) => s.setShowCreateModal);
  const tourActive = useOnboardingStore((s) => s.active);
  const [filter, setFilter] = useState<LobbyFilter>("all");
  const [query, setQuery] = useState("");
  const [showDeleted, setShowDeleted] = useState(false);
  const projectImport = useProjectImport();
  const cardActions = useProjectCardActions(reloadSettled);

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
          <ul aria-label={t("lobby_projects_label")} className="grid grid-cols-[repeat(auto-fill,minmax(280px,1fr))] gap-4 pt-5">
            {shown.map((project) => (
              <li key={project.name} className="flex min-w-0 flex-col">
                <ProjectCard
                  project={project}
                  actions={cardActions.actions}
                  operation={cardActions.operations.get(project.name)}
                  exporting={cardActions.exportingProjects.has(project.name)}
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
      {error && (
        <div className="flex flex-wrap items-center gap-2">
          <p role="alert" className="text-sm text-destructive">{error}</p>
          <Button variant="outline" size="sm" onClick={() => void invalidateProjectList()}>{t("common:retry")}</Button>
        </div>
      )}
      {!error && content}

      {projectImport.element}
      {cardActions.element}
      <DeletedProjectsDialog open={showDeleted} onClose={() => setShowDeleted(false)} />
      {showCreateModal && <CreateProjectModal />}
    </PageShell>
  );
}
