import { useEffect, useRef } from "react";
import { useTranslation } from "react-i18next";
import { setApiReadOnly } from "@/api";
import { buildDemoProjectData, buildDemoScripts, isDemoProject } from "@/onboarding/demo-project";
import { useAppStore } from "@/stores/app-store";
import { useAssistantStore } from "@/stores/assistant-store";
import { useCostStore } from "@/stores/cost-store";
import { normalizeScriptFile, shouldLoadEpisodeScript, useProjectsStore } from "@/stores/projects-store";
import { errMsg } from "@/utils/async";

/**
 * 工作台的项目与按集投影加载（#4044），新旧工作台共用。
 *
 * - 进入项目：读 `/workspace` 广度投影（不含各集脚本正文）；直接打开某集时并行推测读取该集脚本，
 *   冷开时只请求该集的 `workspace?episodes=N`。
 * - 切集：只加载本集绑定的脚本文件，不读取其他集，也不回退到全项目详情接口。
 * - overview 为 true 且没有当前集时走首页轻量快照（`include_episodes=false`）。
 */
export function useWorkspaceProjection(projectName: string | null, routeEpisode: number | null, isOverviewRoute: boolean) {
  const { setCurrentProject, setProjectDetailLoading } = useProjectsStore();
  const currentProjectData = useProjectsStore((s) => s.currentProjectName === projectName ? s.currentProjectData : null);
  const retryEpisodeProjection = useProjectsStore((s) => s.currentProjectName === projectName && s.currentProjectData !== null && !s.currentProjectData.status && !s.projectDetailLoading);
  const { t } = useTranslation("onboarding");
  const tRef = useRef(t);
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

    if (isDemoProject(projectName)) {
      setApiReadOnly(true);
      setProjectDetailLoading(false);
      return () => {
        setApiReadOnly(false);
        setCurrentProject(null, null);
      };
    }

    let disposed = false;
    setApiReadOnly(false);
    setProjectDetailLoading(true);
    setCurrentProject(projectName, null);
    void useProjectsStore
      .getState()
      .refreshProject(projectName, {
        onError: (err) =>
          useAppStore.getState().pushToast(tRef.current("dashboard:project_load_failed", { message: errMsg(err) }), "error"),
      })
      .then(() => {
        if (!disposed) setProjectDetailLoading(false);
      });

    return () => {
      disposed = true;
      useCostStore.getState().clear();
      setCurrentProject(null, null);
    };
  }, [projectName, setCurrentProject, setProjectDetailLoading]);

  useEffect(() => {
    if (!projectName || isDemoProject(projectName)) return;
    const store = useProjectsStore.getState();
    if (routeEpisode === null) {
      if (store.activeEpisodeScript.episode !== null || Object.keys(store.currentScripts).length > 0) {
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
    }
    const epMeta = currentProjectData?.episodes.find((entry) => entry.episode === routeEpisode);
    if (!currentProjectData || (!currentProjectData.status && epMeta && epMeta.script_status === undefined)) {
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
    void store.loadEpisodeScript(projectName, routeEpisode, boundFile, {
      onError: (err) =>
        useAppStore.getState().pushToast(tRef.current("dashboard:project_load_failed", { message: errMsg(err) }), "error"),
    });
  }, [projectName, routeEpisode, isOverviewRoute, currentProjectData, retryEpisodeProjection]);

  useEffect(() => {
    if (!projectName || !isDemoProject(projectName)) return;
    setCurrentProject(projectName, buildDemoProjectData(t), buildDemoScripts(t));
  }, [projectName, setCurrentProject, t]);
}
