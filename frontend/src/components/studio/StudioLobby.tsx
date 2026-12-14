import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "wouter";
import { Clapperboard, Plus, Search, Trash2 } from "lucide-react";
import { API } from "@/api";
import { settingsSectionPath } from "@/app-routes";
import { ProjectCard } from "@/components/pages/lobby/ProjectCard";
import { useProjectCardActions } from "@/components/pages/lobby/useProjectCardActions";
import { useProjectImport } from "@/components/pages/lobby/useProjectImport";
import { subscribeProjectRestored } from "@/components/pages/settings/project-restored";
import { Button, buttonVariants } from "@/components/ui/button";
import { Empty, EmptyContent, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle } from "@/components/ui/empty";
import { InputGroup, InputGroupAddon, InputGroupInput } from "@/components/ui/input-group";
import { useStudioGlassScope } from "@/studio-glass";
import { useAppStore } from "@/stores/app-store";
import type { RefreshProjectResult } from "@/stores/projects-store";
import type { ProjectSummary } from "@/types";
import { errMsg, isAbortError } from "@/utils/async";
import { getProjectDisplayName } from "@/utils/projects/project-display";
import { LobbyTopBar } from "./lobby/LobbyTopBar";
import { NewProjectDialog } from "./lobby/NewProjectDialog";
import { studioProjectPath } from "./studio-location";

type ListState = { projects: ProjectSummary[] } | { error: string } | null;

/** 项目列表：首次加载显示加载态，之后的刷新（导入、改名、删除）静默替换，失败时保留原列表。 */
function useStudioProjects() {
  // 创建请求可能来自已卸载的大厅，由当前大厅回读最新列表。
  const projectListRevision = useAppStore((s) => s.projectListRevision);
  const [state, setState] = useState<ListState>(null);
  const [refreshEpoch, setRefreshEpoch] = useState(0);
  const controllerRef = useRef<AbortController | null>(null);

  const load = useCallback(async (): Promise<RefreshProjectResult> => {
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    try {
      const res = await API.listProjects({ signal: controller.signal });
      if (controller.signal.aborted) return "cancelled";
      setState(res);
      setRefreshEpoch((value) => value + 1);
      return "success";
    } catch (error) {
      if (controller.signal.aborted || isAbortError(error)) return "cancelled";
      setState((previous) => (previous && "projects" in previous ? previous : { error: errMsg(error) }));
      return "failed";
    }
  }, []);

  useEffect(() => {
    void load();
    return () => controllerRef.current?.abort();
  }, [load, projectListRevision]);

  const retry = useCallback(() => {
    setState(null);
    void load();
  }, [load]);
  return { state, refreshEpoch, reload: useCallback(() => void load(), [load]), reloadSettled: load, retry };
}

/**
 * 新工作台大厅：玻璃顶栏承担全局导航（项目、全局资产库、活跃 Agent、任务、设置、账号），不显示项目侧栏。
 * 只按项目名搜索；新建项目的四种起点与从备份导入都在同一个新建弹窗里。
 */
export function StudioLobby() {
  useStudioGlassScope();
  const { t } = useTranslation("dashboard");
  const { state, refreshEpoch, reload, reloadSettled, retry } = useStudioProjects();
  useEffect(() => subscribeProjectRestored(reload), [reload]);
  const [query, setQuery] = useState("");
  const [creating, setCreating] = useState(false);
  const cardActions = useProjectCardActions({ reload, reloadSettled });
  const projectImport = useProjectImport({
    onImported: reload,
    onPicked: () => setCreating(false),
    projectPath: studioProjectPath,
  });
  const projects = state && "projects" in state ? state.projects : null;
  // 卡片与顶栏用同一个显示名。附在重名项目后的 ID 不参与搜索。
  const { labels, shown } = useMemo(() => {
    const titles = new Map<string, string>();
    const counts = new Map<string, number>();
    for (const project of projects ?? []) {
      const title = getProjectDisplayName(project.title, t("untitled_project"));
      titles.set(project.name, title);
      counts.set(title, (counts.get(title) ?? 0) + 1);
    }
    const q = query.trim().toLocaleLowerCase();
    const shown = (projects ?? []).filter(({ name }) => !q || titles.get(name)?.toLocaleLowerCase().includes(q));
    for (const [name, title] of titles) {
      if ((counts.get(title) ?? 0) > 1) titles.set(name, t("studio_lobby_project_with_id", { title, name }));
    }
    return { labels: titles, shown };
  }, [projects, query, t]);
  const hasProjects = !!projects?.length;

  let content;
  if (state === null) {
    content = <p role="status" className="py-16 text-center text-sm text-muted-foreground">{t("loading_projects")}</p>;
  } else if ("error" in state) {
    content = (
      <div className="flex flex-col items-start gap-2">
        <p role="alert" className="text-sm wrap-break-word text-destructive">{t("lobby_load_failed", { message: state.error })}</p>
        <Button variant="outline" size="sm" onClick={retry}>{t("common:retry")}</Button>
      </div>
    );
  } else if (!hasProjects) {
    content = (
      <Empty>
        <EmptyHeader>
          <EmptyMedia variant="icon">
            <Clapperboard aria-hidden />
          </EmptyMedia>
          <EmptyTitle>{t("lobby_empty_title")}</EmptyTitle>
          <EmptyDescription>{t("studio_lobby_empty_desc")}</EmptyDescription>
        </EmptyHeader>
        <EmptyContent>
          <Button onClick={() => setCreating(true)}>
            <Plus aria-hidden data-icon="inline-start" />
            {t("lobby_new_project")}
          </Button>
        </EmptyContent>
      </Empty>
    );
  } else if (shown.length === 0) {
    content = (
      <Empty>
        <EmptyHeader>
          <EmptyTitle>{t("studio_lobby_search_empty", { query: query.trim() })}</EmptyTitle>
        </EmptyHeader>
        <EmptyContent>
          <Button variant="outline" onClick={() => setQuery("")}>{t("studio_lobby_clear_search")}</Button>
        </EmptyContent>
      </Empty>
    );
  } else {
    content = (
      <ul aria-label={t("lobby_projects_label")} className="grid grid-cols-[repeat(auto-fill,minmax(16rem,1fr))] gap-4">
        {shown.map((project) => (
          <li key={project.name} className="flex min-w-0 flex-col">
            <ProjectCard
              project={project}
              href={studioProjectPath(project.name)}
              displayName={labels.get(project.name)}
              actions={cardActions.actions}
              operation={cardActions.operations.get(project.name)}
              exporting={cardActions.exportingProjects.has(project.name)}
              refreshEpoch={refreshEpoch}
            />
          </li>
        ))}
      </ul>
    );
  }

  return (
    <div className="surface-canvas flex h-dvh flex-col gap-2 overflow-hidden p-2">
      <LobbyTopBar labels={labels} />
      <main className="surface-island relative min-h-0 flex-1 overflow-y-auto">
        <div className="mx-auto flex max-w-7xl flex-col gap-5 p-6">
          <div className="flex flex-wrap items-center gap-3">
            <h1 className="mr-auto text-xl font-semibold">{t("studio_lobby_title")}</h1>
            {hasProjects ? (
              <>
                <InputGroup className="w-72 max-w-full">
                  <InputGroupAddon>
                    <Search aria-hidden />
                  </InputGroupAddon>
                  <InputGroupInput
                    type="search"
                    value={query}
                    onChange={(event) => setQuery(event.target.value)}
                    aria-label={t("studio_lobby_search_label")}
                    placeholder={t("studio_lobby_search_label")}
                    autoComplete="off"
                    spellCheck={false}
                  />
                </InputGroup>
                <Button onClick={() => setCreating(true)}>
                  <Plus aria-hidden data-icon="inline-start" />
                  {t("lobby_new_project")}
                </Button>
              </>
            ) : null}
          </div>
          {content}
          <Link
            href={settingsSectionPath("general", { focus: "deleted-projects" })}
            className={buttonVariants({ variant: "ghost", size: "sm", className: "self-end text-muted-foreground" })}
          >
            <Trash2 aria-hidden data-icon="inline-start" />
            {t("lobby_deleted_projects")}
          </Link>
        </div>
      </main>
      {creating && (
        <NewProjectDialog
          onClose={() => setCreating(false)}
          onImportBackup={projectImport.openPicker}
          importing={projectImport.importing}
        />
      )}
      {projectImport.element}
      {cardActions.element}
    </div>
  );
}
