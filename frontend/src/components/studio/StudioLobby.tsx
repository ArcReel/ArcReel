import { useCallback, useDeferredValue, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Clapperboard, Film, Loader2, Plus, Search } from "lucide-react";
import { useLocation } from "wouter";
import { API } from "@/api";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { ResumeHeroIsland } from "./lobby/ResumeHeroIsland";
import { lobbyProjects, projectIndex, type LobbyFilter, type LobbySort } from "./lobby/model/lobby-projects";
import { LobbyProjectCard, type ProjectCardActions } from "./lobby/LobbyProjectCard";
import { useProjectCardActions } from "./lobby/useProjectCardActions";
import { useProjectImport } from "./lobby/useProjectImport";
import { invalidateProjectList, readProjectList, subscribeProjectList, type ListMode } from "./lobby/model/list-refresh";
import { Button } from "@/components/ui/button";
import { Empty, EmptyContent, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle } from "@/components/ui/empty";
import { InputGroup, InputGroupAddon, InputGroupInput } from "@/components/ui/input-group";
import { useAuthStore } from "@/stores/auth-store";
import { useAppStore } from "@/stores/app-store";
import { useConfigStatusStore } from "@/stores/config-status-store";
import { useOnboardingStore } from "@/stores/onboarding-store";
import { useProjectsStore, type RefreshProjectResult } from "@/stores/projects-store";
import type { ProjectSummary } from "@/types";
import { errMsg, isAbortError } from "@/utils/async";
import { getProjectDisplayName } from "@/utils/projects/project-display";
import { GlobalBodySkeleton } from "./shared/StudioSkeleton";
import { markSampleTourPending } from "@/onboarding/fresh-project";
import { LazyBoundary } from "@/components/shared/LazyBoundary";
import { lazyNamed } from "@/utils/lazy-component";
import { studioProjectPath } from "./studio-location";

const NewProjectDialog = lazyNamed(() => import("./lobby/NewProjectDialog"), "NewProjectDialog");

const PROGRESSIVE_THRESHOLD = 48;
const PROGRESSIVE_BATCH_SIZE = 24;
const PROGRESSIVE_ROOT_MARGIN = "0px 0px 480px 0px";

type ListState = { projects: ProjectSummary[] } | { error: string } | null;

/** 项目列表：首次加载显示加载态，之后的刷新（导入、改名、删除）静默替换，读取失败时隐藏可能失效的卡片。 */
function useStudioProjects() {
  const [state, setState] = useState<ListState>(() => {
    const { projects, projectsSessionVersion } = useProjectsStore.getState();
    return projectsSessionVersion === useAuthStore.getState().sessionVersion ? { projects } : null;
  });
  const [refreshEpoch, setRefreshEpoch] = useState(0);
  const controllerRef = useRef<AbortController | null>(null);

  const load = useCallback(async (mode: ListMode): Promise<RefreshProjectResult> => {
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    try {
      const res = await readProjectList(controller.signal, mode);
      if (controller.signal.aborted) return "cancelled";
      useProjectsStore.getState().setProjects(res.projects);
      setState(res);
      setRefreshEpoch((value) => value + 1);
      return "success";
    } catch (error) {
      if (controller.signal.aborted || isAbortError(error)) return "cancelled";
      setState({ error: errMsg(error) });
      return "failed";
    }
  }, []);

  // 先发出首屏列表请求，再让顶栏启动会话与任务轮询。
  useLayoutEffect(() => {
    const unsubscribe = subscribeProjectList(load);
    void invalidateProjectList("initial");
    return () => {
      unsubscribe();
      controllerRef.current?.abort();
    };
  }, [load]);

  function retry() {
    setState(null);
    void invalidateProjectList();
  }
  return { state, refreshEpoch, retry };
}

/**
 * 新工作台大厅：玻璃顶栏承担全局导航（项目、全局资产库、活跃 Agent、任务、设置、账号），不显示项目侧栏。
 * 只按项目名搜索；新建项目的四种起点与从备份导入都在同一个新建弹窗里。
 */
export function StudioLobby() {
  const { t, i18n, ready } = useTranslation(["dashboard", "onboarding"]);
  const [, navigate] = useLocation();
  const { state, refreshEpoch, retry } = useStudioProjects();
  const [query, setQuery] = useState("");
  const deferredQuery = useDeferredValue(query);
  const [creating, setCreating] = useState(() => useOnboardingStore.getState().takeNewProjectRequest());
  const [openingSample, setOpeningSample] = useState(false);
  const availableMedia = useConfigStatusStore((s) => s.availableMediaTypes);
  const onboardingLive = useOnboardingStore((s) => s.seen === false || s.active);
  const needsSetup = onboardingLive && !availableMedia.includes("image") && !availableMedia.includes("video");
  async function openSample() {
    setOpeningSample(true);
    try {
      const { name } = await API.openSampleProject(i18n.resolvedLanguage ?? i18n.language);
      markSampleTourPending(name);
      void useOnboardingStore.getState().refreshProgress();
      navigate(studioProjectPath(name));
    } catch (error) {
      useAppStore.getState().pushToast(t("onboarding:sample_failed", { message: errMsg(error) }), "error");
    } finally {
      setOpeningSample(false);
    }
  }
  const cardActions = useProjectCardActions();
  const actionsRef = useRef(cardActions.actions);
  useLayoutEffect(() => {
    actionsRef.current = cardActions.actions;
  }, [cardActions.actions]);
  const stableActions = useMemo<ProjectCardActions>(() => ({
    onDuplicate: (project) => actionsRef.current.onDuplicate(project),
    onRename: (project) => actionsRef.current.onRename(project),
    onExport: (project) => actionsRef.current.onExport(project),
    onDelete: (project) => actionsRef.current.onDelete(project),
    onStartRetry: (name) => actionsRef.current.onStartRetry(name),
    onFinish: (name) => actionsRef.current.onFinish(name),
    onRepaired: () => actionsRef.current.onRepaired(),
  }), []);
  const projectImport = useProjectImport({
    onPicked: () => setCreating(false),
    projectPath: studioProjectPath,
  });
  const projects = state && "projects" in state ? state.projects : null;
  const [filter, setFilter] = useState<LobbyFilter>("all");
  const [sort, setSort] = useState<LobbySort>("recent");
  const search = useRef<HTMLInputElement>(null);
  const sentinelRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    function focusSearch(event: KeyboardEvent) {
      if (!(event.metaKey || event.ctrlKey) || event.key.toLowerCase() !== "k" || !search.current ||
        document.querySelector('[role="dialog"],[role="alertdialog"]')) return;
      event.preventDefault();
      search.current.focus();
      search.current.select();
    }
    window.addEventListener("keydown", focusSearch);
    return () => window.removeEventListener("keydown", focusSearch);
  }, []);
  const { labels, titles } = useMemo(() => projectIndex(
    projects ?? [],
    project => getProjectDisplayName(project.title, t("untitled_project")),
    (title, name) => t("studio_lobby_project_with_id", { title, name }),
  ), [projects, t]);
  const { hero, cards } = useMemo(() => lobbyProjects(projects ?? [], titles, deferredQuery, filter, sort),
    [projects, titles, deferredQuery, filter, sort]);
  const windowKey = `${deferredQuery.trim().toLocaleLowerCase()}\0${filter}\0${sort}`;
  const progressive = typeof IntersectionObserver !== "undefined" && cards.length > PROGRESSIVE_THRESHOLD;
  const [limitState, setLimitState] = useState({ key: windowKey, count: PROGRESSIVE_BATCH_SIZE });
  const visibleCount = progressive
    ? Math.min(cards.length, limitState.key === windowKey ? limitState.count : PROGRESSIVE_BATCH_SIZE)
    : cards.length;
  const hasMore = progressive && visibleCount < cards.length;
  useEffect(() => {
    const node = sentinelRef.current;
    if (!hasMore || !node || typeof IntersectionObserver === "undefined") return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (!entries.some((entry) => entry.isIntersecting)) return;
        setLimitState((prev) => ({
          key: windowKey,
          count: Math.min(
            cards.length,
            (prev.key === windowKey ? prev.count : PROGRESSIVE_BATCH_SIZE) + PROGRESSIVE_BATCH_SIZE,
          ),
        }));
      },
      { rootMargin: PROGRESSIVE_ROOT_MARGIN },
    );
    observer.observe(node);
    return () => observer.disconnect();
  }, [cards.length, hasMore, visibleCount, windowKey]);
  const visibleCards = useMemo(() => (hasMore ? cards.slice(0, visibleCount) : cards), [cards, hasMore, visibleCount]);
  const cardProps = (project: ProjectSummary) => ({
    project, href: studioProjectPath(project.name), displayName: labels.get(project.name),
    actions: stableActions, operation: cardActions.operations.get(project.name),
    exporting: cardActions.exportingProjects.has(project.name), refreshEpoch,
  });
  const sortOptions = useMemo(
    () => (["recent", "oldest", "title"] as const).map(value => ({ value, label: t(`lobby_sort_${value}`) })),
    [t],
  );
  const hasProjects = !!projects?.length;

  if (!ready || state === null) return <GlobalBodySkeleton />;

  let content;
  if ("error" in state) {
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
        <EmptyContent className="flex-row flex-wrap justify-center">
          <Button data-onboarding="sample-project" variant={needsSetup ? "default" : "outline"} disabled={openingSample} onClick={() => void openSample()}>
            {openingSample ? <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" /> : <Film aria-hidden data-icon="inline-start" />}
            {t("onboarding:sample_open")}
          </Button>
          <Button data-onboarding="new-project" variant={needsSetup ? "outline" : "default"}
            onPointerEnter={NewProjectDialog.preload} onFocus={NewProjectDialog.preload}
            onClick={() => setCreating(true)}>
            <Plus aria-hidden data-icon="inline-start" />
            {t("lobby_new_project")}
          </Button>
        </EmptyContent>
        {needsSetup && (
          <p className="mt-2 max-w-md text-center text-xs text-muted-foreground">
            {t("onboarding:lobby_unconfigured_hint")}
          </p>
        )}
      </Empty>
    );
  } else if (!hero && !cards.length) {
    const trimmed = deferredQuery.trim();
    content = (
      <Empty>
        <EmptyHeader>
          <EmptyTitle>{trimmed ? t("studio_lobby_search_empty", { query: trimmed }) : t("lobby_filter_empty")}</EmptyTitle>
        </EmptyHeader>
        <EmptyContent>
          <Button variant="outline" onClick={() => { setQuery(""); setFilter("all"); }}>{t(trimmed ? "studio_lobby_clear_search" : "all_projects")}</Button>
        </EmptyContent>
      </Empty>
    );
  } else {
    content = (
      <>
        <ul aria-label={t("lobby_projects_label")} className="grid grid-cols-[repeat(auto-fill,minmax(min(100%,17rem),1fr))] gap-4">
          {visibleCards.map(project => (
            <li key={project.name} className="flex min-w-0 flex-col [content-visibility:auto] [contain-intrinsic-size:auto_22rem]">
              <LobbyProjectCard {...cardProps(project)} />
            </li>
          ))}
        </ul>
        {hasMore && <div ref={sentinelRef} aria-hidden className="h-1 w-full" />}
      </>
    );
  }

  return (
    <>
      <main className="min-h-0 flex-1 overflow-y-auto [scrollbar-gutter:stable]">
        <div className="mx-auto flex max-w-7xl flex-col gap-3 px-3 py-4 sm:gap-5 sm:px-6 sm:py-6">
          <div className="flex flex-wrap items-center gap-3">
            <h1 className="mr-auto max-sm:min-w-0 max-sm:flex-1 max-sm:text-xl text-2xl font-semibold tracking-tight">{t("studio_lobby_title")}</h1>
            {hasProjects ? (
              <>
                <InputGroup className="w-full max-w-full max-sm:order-last max-sm:min-h-[44px] sm:w-72">
                  <InputGroupAddon>
                    <Search aria-hidden />
                  </InputGroupAddon>
                  <InputGroupInput
                    ref={search}
                    type="search"
                    value={query}
                    onChange={(event) => setQuery(event.target.value)}
                    aria-label={t("studio_lobby_search_label")}
                    placeholder={t("studio_lobby_search_label")}
                    autoComplete="off"
                    spellCheck={false}
                  />
                  <InputGroupAddon align="inline-end" className="max-md:hidden [@media(pointer:coarse)]:hidden">
                    <kbd aria-hidden>⌘K</kbd>
                  </InputGroupAddon>
                </InputGroup>
                <Button data-onboarding="new-project"
                  onPointerEnter={NewProjectDialog.preload} onFocus={NewProjectDialog.preload}
                  onClick={() => setCreating(true)}>
                  <Plus aria-hidden data-icon="inline-start" />
                  {t("lobby_new_project")}
                </Button>
              </>
            ) : null}
          </div>
          {hasProjects && <div className="flex items-center justify-between gap-2 sm:flex-wrap sm:gap-3">
            <div className="min-w-0 max-w-full overflow-x-auto max-sm:[scrollbar-width:none]">
              <SegmentedControl<LobbyFilter> className="max-sm:[&>button]:px-2" label={t("lobby_filter")} value={filter} onChange={setFilter}
                options={[
                  { value: "all", label: t("all") },
                  { value: "in_progress", label: t("lobby_card_status_in_progress") },
                  { value: "exported", label: t("lobby_exported") },
                  { value: "draft", label: t("lobby_draft") },
                ]} />
            </div>
            <Select items={sortOptions} value={sort} onValueChange={(value) => { if (value) setSort(value); }}>
              <SelectTrigger aria-label={t("lobby_sort")} className="glass-surface rounded-xl max-sm:min-h-[44px] max-sm:max-w-[40%] max-sm:shrink-0">
                <SelectValue />
              </SelectTrigger>
              <SelectContent align="end" alignItemWithTrigger={false} className="sg-popup animate-none!">
                {sortOptions.map(({ value, label }) => <SelectItem key={value} value={value}>{label}</SelectItem>)}
              </SelectContent>
            </Select>
          </div>}
          {hero && <div data-onboarding="project-entry"><ResumeHeroIsland {...cardProps(hero)} /></div>}
          {content}
        </div>
      </main>
      {creating && (
        <LazyBoundary variant="none">
          <NewProjectDialog
            onClose={() => setCreating(false)}
            onImportBackup={projectImport.openPicker}
            importing={projectImport.importing}
          />
        </LazyBoundary>
      )}
      {projectImport.element}
      {cardActions.element}
    </>
  );
}
