import { create } from "zustand";
import { registerDiagnosticItemLocator } from "@/api/errors";
import { findEpisodeItem, isLocatableItemId } from "@/utils/episode-item";
import { useAuthStore } from "./auth-store";
import { useItemLocationsStore } from "./item-locations-store";
import { createWorkspaceRefreshCoordinator, type CommitCurrentProjectFn } from "./projects/refresh-coordinator";
import { createEpisodeScriptLoader } from "./projects/script-loader";
import {
  IDLE_ACTIVE_SCRIPT,
  type ProjectRefreshScope,
  type ProjectsState,
  type RefreshProjectResult,
} from "./projects/types";
import {
  buildCommitProjectPatch,
  episodeScriptRevisionKey,
  normalizeScriptFile,
  shouldLoadEpisodeScript,
} from "./projects/workspace-projection";

export type { ProjectRefreshScope, RefreshProjectResult };
export {  episodeScriptRevisionKey, normalizeScriptFile, shouldLoadEpisodeScript };

// 与工作区并发发出的请求属于即将到达的首份快照，后续刷新才使结果失效。
export function workspaceRequestRevision(state: ProjectsState, project: string) {
  const revision = state.projectSnapshotRevisions[project] ?? 0;
  return state.currentProjectName === project && state.currentProjectData ? revision : revision + 1;
}

export const useProjectsStore = create<ProjectsState>((set, get, store) => {
  const scriptLoader = createEpisodeScriptLoader({
    get,
    set,
    subscribe: store.subscribe,
  });

  const commitCurrentProject: CommitCurrentProjectFn = (
    name, data, scripts, fingerprints, scope, rotateOnChange, projection,
  ) => {
    const prevName = get().currentProjectName;
    const projectChanged = name !== prevName;
    if (projectChanged && rotateOnChange) {
      refreshCoordinator.rotateProjectScope();
      scriptLoader.rotateScriptScope();
      useItemLocationsStore.getState().reset(name);
    } else if (projectChanged) {
      if (get().activeEpisodeScript.projectName !== null && get().activeEpisodeScript.projectName !== name) {
        scriptLoader.rotateScriptScope();
      }
      if (useItemLocationsStore.getState().projectName !== name) {
        useItemLocationsStore.getState().reset(name);
      }
    }
    if (name === null || data === null || Boolean(data.status)) {
      refreshCoordinator.rotatePreviewScope();
    }
    set((s) => ({
      ...buildCommitProjectPatch(s, {
        name,
        data,
        scripts,
        fingerprints,
        scope,
        projectChanged,
        scriptGeneration: scriptLoader.getGeneration(),
        previewAssets: projection?.previewAssets,
      }),
      migrationReport: projection ? projection.migrationReport ?? null : projectChanged || !data ? null : s.migrationReport,
    }));
  };

  const refreshCoordinator = createWorkspaceRefreshCoordinator({
    get,
    commitCurrentProject,
    reconcileActiveEpisode: scriptLoader.reconcileActiveEpisodeAfterWorkspace,
    onProjectScopeRotated: scriptLoader.resetProjectBaseline,
  });

  return {
    projects: [],
    projectsSessionVersion: null,
    projectsLoading: false,
    currentProjectName: null,
    currentProjectData: null,
    migrationReport: null,
    previewAssets: null,
    currentScripts: {},
    activeEpisodeScript: IDLE_ACTIVE_SCRIPT,
    projectDetailLoading: false,
    projectSnapshotRevisions: {},
    projectWideRevisions: {},
    episodeRevisions: {},
    assetRevisions: {},
    showCreateModal: false,
    creatingProject: false,
    assetFingerprints: {},
    hasLoadedAnyProject: false,

    setProjects: (projects) => set({ projects, projectsSessionVersion: useAuthStore.getState().sessionVersion }),
    setProjectsLoading: (loading) => set({ projectsLoading: loading }),
    setCurrentProject: (name, data, scripts, fingerprints, scope) => {
      commitCurrentProject(name, data, scripts, fingerprints, scope, true);
    },
    setProjectDetailLoading: (loading) => set({ projectDetailLoading: loading }),
    setShowCreateModal: (show) => set({ showCreateModal: show }),
    setCreatingProject: (creating) => set({ creatingProject: creating }),
    updateAssetFingerprints: (fps) =>
      set((s) => ({ assetFingerprints: { ...s.assetFingerprints, ...fps } })),
    getAssetFingerprint: (path) => get().assetFingerprints[path] ?? null,

    loadEpisodeScript: scriptLoader.loadEpisodeScript,
    receiveScriptBaseline: scriptLoader.receiveScriptBaseline,
    clearActiveEpisodeScript: scriptLoader.clearActiveEpisodeScript,

    hydrateEpisodeWorkspace: refreshCoordinator.hydrateEpisodeWorkspace,
    hydrateOverviewWorkspace: refreshCoordinator.hydrateOverviewWorkspace,
    cancelWorkspacePreviewHydration: refreshCoordinator.cancelWorkspacePreviewHydration,
    refreshProject: refreshCoordinator.refreshProject,
  };
});

registerDiagnosticItemLocator({
  resolvePosition(unitId) {
    const { currentProjectName, currentScripts } = useProjectsStore.getState();
    const localPosition = findEpisodeItem(currentScripts, unitId)?.position;
    if (typeof localPosition === "number") return localPosition;
    return currentProjectName
      ? (useItemLocationsStore.getState().getLocation(currentProjectName, unitId)?.position ?? undefined)
      : undefined;
  },
  async locateDiagnosticItems(project, result, signal) {
    const { currentProjectName, currentScripts } = useProjectsStore.getState();
    if (!project || project !== currentProjectName || signal?.aborted) return;
    const ids = result.problems.flatMap((problem) => {
      const id = problem.unit_id;
      if (problem.location_status === "deleted" || problem.location_status === "ambiguous") return [];
      if (!id || typeof problem.position === "number" || !isLocatableItemId(id) || findEpisodeItem(currentScripts, id)) {
        return [];
      }
      return [id];
    });
    if (ids.length) await useItemLocationsStore.getState().locateNow(project, ids, signal);
  },
});
