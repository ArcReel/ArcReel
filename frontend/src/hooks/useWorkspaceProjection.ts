import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useAppStore } from "@/stores/app-store";
import { useAssistantStore } from "@/stores/assistant-store";
import { normalizeScriptFile, shouldLoadEpisodeScript, useProjectsStore } from "@/stores/projects-store";
import { ApiRequestError } from "@/api/errors";
import { errMsg } from "@/utils/async";

/**
 * 工作台的项目与按集投影加载（#4044）。
 *
 * - 进入项目：读一次 `/workspace` 广度投影（不含各集脚本正文）；直接打开某集时并行推测读取该集脚本，
 *   不再同时重复请求 `/workspace` 与 `/workspace?episodes=N`。
 * - 切集：只加载本集绑定的脚本文件，不读取其他集，也不回退到全项目详情接口。
 * - overview 为 true 且没有当前集时走首页轻量快照（`include_episodes=false`）。
 */
export function useWorkspaceProjection(projectName: string | null, routeEpisode: number | null, isOverviewRoute: boolean) {
  const setCurrentProject = useProjectsStore((s) => s.setCurrentProject);
  const setProjectDetailLoading = useProjectsStore((s) => s.setProjectDetailLoading);
  const currentProjectData = useProjectsStore((s) => s.currentProjectName === projectName ? s.currentProjectData : null);
  const retryEpisodeProjection = useProjectsStore((s) => s.currentProjectName === projectName && s.currentProjectData !== null && !s.currentProjectData.status && !s.projectDetailLoading);
  const { t } = useTranslation("dashboard");
  const [missing, setMissing] = useState<string | null>(null);
  const tRef = useRef(t);
  const previousEpisode = useRef(routeEpisode);
  useEffect(() => {
    tRef.current = t;
  }, [t]);

  useEffect(() => {
    if (!projectName) return;

    const assistantState = useAssistantStore.getState();
    assistantState.setSessions([]);
    assistantState.setCurrentSessionId(null);
    assistantState.resetTimeline();
    assistantState.setSessionStatus(null);
    assistantState.setIsDraftSession(false);

    let disposed = false;
    setProjectDetailLoading(true);
    setCurrentProject(projectName, null);
    void useProjectsStore
      .getState()
      .refreshProject(projectName, {
        onError: (err) => {
          if (disposed) return;
          if (err instanceof ApiRequestError && err.status === 404) setMissing(projectName);
          else useAppStore.getState().pushToast(tRef.current("dashboard:project_load_failed", { message: errMsg(err) }), "error");
        },
      })
      .then(() => {
        if (!disposed) setProjectDetailLoading(false);
      });

    return () => {
      disposed = true;
      setCurrentProject(null, null);
    };
  }, [projectName, setCurrentProject, setProjectDetailLoading]);

  useEffect(() => {
    if (!projectName) return;
    const store = useProjectsStore.getState();
    const returning = previousEpisode.current === null;
    previousEpisode.current = routeEpisode;
    if (routeEpisode === null) {
      // 项目页保留上一集的正文和修订号，返回时可同步渲染；切集、切项目仍由加载器失效。
      const active = store.activeEpisodeScript;
      const cached = active.projectName === projectName && active.scriptFile &&
        store.currentScripts[active.scriptFile]?.episode === active.episode;
      if (!cached && (active.episode !== null || Object.keys(store.currentScripts).length > 0)) {
        store.clearActiveEpisodeScript();
      }
      if (isOverviewRoute && !currentProjectData && store.projectDetailLoading) {
        void store.hydrateOverviewWorkspace(projectName);
        return () => useProjectsStore.getState().cancelWorkspacePreviewHydration();
      }
      return;
    }
    if (!currentProjectData) {
      void store.loadEpisodeScript(projectName, routeEpisode, `episode_${routeEpisode}.json`, {
        speculative: true,
      });
      return;
    }
    const epMeta = currentProjectData.episodes.find((entry) => entry.episode === routeEpisode);
    if (!currentProjectData.status && epMeta && epMeta.script_status === undefined) {
      void store.hydrateEpisodeWorkspace(projectName, routeEpisode, {
        onError: (error) =>
          useAppStore.getState().pushToast(tRef.current("dashboard:project_load_failed", { message: errMsg(error) }), "error"),
      });
      return () => useProjectsStore.getState().cancelWorkspacePreviewHydration();
    }
    const boundFile = normalizeScriptFile(epMeta?.script_file);
    if (!epMeta || !shouldLoadEpisodeScript(epMeta) || !boundFile) {
      if (
        store.activeEpisodeScript.episode !== routeEpisode ||
        store.activeEpisodeScript.status !== "missing" ||
        Object.keys(store.currentScripts).length > 0
      ) {
        store.clearActiveEpisodeScript();
      }
      return;
    }
    // 只在从项目页返回时校验一次，避免每次项目快照更新都重复拉取正文。
    const active = store.activeEpisodeScript;
    const revalidate = returning && active.projectName === projectName && active.episode === routeEpisode &&
      active.scriptFile === boundFile && active.status === "ready";
    void store.loadEpisodeScript(projectName, routeEpisode, boundFile, {
      ...(revalidate && { force: true, background: true }),
      onError: (err) =>
        useAppStore.getState().pushToast(tRef.current("dashboard:project_load_failed", { message: errMsg(err) }), "error"),
    });
  }, [projectName, routeEpisode, isOverviewRoute, currentProjectData, retryEpisodeProjection]);

  return missing !== null && missing === projectName && !currentProjectData;
}
