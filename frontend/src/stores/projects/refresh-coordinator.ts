import type { StoreApi } from "zustand";
import { API } from "@/api";
import { ApiRequestError } from "@/api/errors";
import type { ArtifactCount, EpisodeScript, ProjectData, WorkspaceResponse } from "@/types";
import { hasEpisodeDraft } from "@/utils/episode-display";
import { useAppStore } from "../app-store";
import type {
  ProjectRefreshScope,
  ProjectsState,
  RefreshProjectOptions,
  RefreshProjectResult,
  WorkspaceRefreshResult,
} from "./types";
import { mergeScopes, mergeWorkspaceProject, needsFullWorkspaceFallback } from "./workspace-projection";

export type CommitCurrentProjectFn = (
  name: string | null,
  data: ProjectData | null,
  scripts: Record<string, EpisodeScript> | undefined,
  fingerprints: Record<string, number> | undefined,
  scope: ProjectRefreshScope | undefined,
  rotateOnChange: boolean,
  projection?: { previewAssets?: Record<string, ArtifactCount>; migrationReport?: WorkspaceResponse["migration_report"] },
) => void;

export interface WorkspaceRefreshCoordinator {
  rotateProjectScope: () => void;
  rotatePreviewScope: () => AbortSignal;
  hydrateEpisodeWorkspace: (
    projectName: string,
    episode: number,
    options?: { onError?: (err: unknown) => void },
  ) => Promise<RefreshProjectResult>;
  hydrateOverviewWorkspace: (
    projectName: string,
    options?: { onError?: (err: unknown) => void },
  ) => Promise<RefreshProjectResult>;
  cancelWorkspacePreviewHydration: () => void;
  refreshProject: (name: string, options?: RefreshProjectOptions) => Promise<RefreshProjectResult>;
}

export function createWorkspaceRefreshCoordinator(deps: {
  get: StoreApi<ProjectsState>["getState"];
  commitCurrentProject: CommitCurrentProjectFn;
  reconcileActiveEpisode: (
    projectName: string,
    project: ProjectData,
    wasInitialLoad: boolean,
    scope: ProjectRefreshScope | undefined,
    onError: (err: unknown) => void,
  ) => Promise<RefreshProjectResult>;
  onProjectScopeRotated: () => void;
}): WorkspaceRefreshCoordinator {
  const { get, commitCurrentProject, reconcileActiveEpisode, onProjectScopeRotated } = deps;

  let refreshRunning = false;
  let queuedName: string | null = null;
  let queuedKeys: string[] = [];
  let queuedScope: ProjectRefreshScope | undefined = undefined;
  let queuedOnErrors: Array<(err: unknown) => void> = [];
  let queuedResolvers: Array<(result: WorkspaceRefreshResult) => void> = [];

  let projectScope = new AbortController();
  let previewScope = new AbortController();

  const rotatePreviewScope = () => {
    previewScope.abort();
    previewScope = new AbortController();
    return previewScope.signal;
  };

  const rotateProjectScope = () => {
    onProjectScopeRotated();
    projectScope.abort();
    projectScope = new AbortController();
    rotatePreviewScope();
  };

  const runRefresh = async (
    name: string,
    keys: string[],
    scope: ProjectRefreshScope | undefined,
    onError: ((err: unknown) => void) | undefined,
    resolvers: Array<(result: WorkspaceRefreshResult) => void>,
  ): Promise<void> => {
    let curName = name;
    let curKeys = keys;
    let curScope = scope;
    let curOnErrors = onError ? [onError] : [];
    let curResolvers = resolvers;

    const reportError = (err: unknown) => {
      curOnErrors.forEach((cb) => {
        try {
          cb(err);
        } catch (callbackErr) {
          console.error("refreshProject onError 回调失败", callbackErr);
        }
      });
    };

    let again = true;
    while (again) {
      again = false;
      let result: WorkspaceRefreshResult = "cancelled";
      const signal = projectScope.signal;
      try {
        const before = get();
        const prior = before.currentProjectName === curName ? before.currentProjectData : null;
        const initialScope = curScope;
        const localIds = new Set(prior?.episodes.map((ep) => ep.episode));
        const requested = !curScope?.projectWide && !curScope?.assets ? curScope?.episodes : undefined;
        const episodes = requested?.length && requested.every((id) => localIds.has(id)) ? requested : undefined;
        if (requested?.length && !episodes) curScope = undefined;

        let res: WorkspaceResponse;
        try {
          res = await API.getWorkspace(curName, episodes ? { signal, episodes } : { signal });
        } catch (error) {
          if (!episodes || signal.aborted || !(error instanceof ApiRequestError) || error.status !== 400) {
            throw error;
          }
          curScope = undefined;
          res = await API.getWorkspace(curName, { signal });
        }

        if (!signal.aborted && needsFullWorkspaceFallback(res, prior)) {
          curScope = undefined;
          res = await API.getWorkspace(curName, { signal });
        }

        const { currentProjectName, currentProjectData, hasLoadedAnyProject } = get();
        const supersededByOtherProject =
          queuedName !== null &&
          queuedName !== curName &&
          (currentProjectName === null || queuedName === currentProjectName);
        const isCurrentProject =
          currentProjectName === curName || (currentProjectName === null && !hasLoadedAnyProject);

        if (!supersededByOtherProject && !signal.aborted && isCurrentProject) {
          const wasInitialLoad =
            prior === null || (!prior.status && before.projectDetailLoading && initialScope === undefined);
          const partial = res.summary.episodes_summary === null;
          const merged = mergeWorkspaceProject(res, partial ? currentProjectData : null);
          const fingerprints = partial
            ? { ...get().assetFingerprints, ...res.asset_fingerprints }
            : res.asset_fingerprints;
          commitCurrentProject(curName, merged, undefined, fingerprints, curScope, false, {
            migrationReport: res.migration_report,
          });
          result = await reconcileActiveEpisode(curName, merged, wasInitialLoad, curScope, reportError);
          if (result === "cancelled") result = "script-cancelled";
          if (curKeys.length > 0 && !signal.aborted) {
            useAppStore.getState().invalidateEntities(curKeys);
          }
          if (signal.aborted) result = "cancelled";
        }
      } catch (err) {
        if (signal.aborted) {
          result = "cancelled";
        } else {
          result = "failed";
          const state = get();
          if (
            state.currentProjectName === curName &&
            !state.currentProjectData &&
            state.activeEpisodeScript.status === "loading"
          ) {
            state.clearActiveEpisodeScript();
          }
          reportError(err);
        }
      }

      curResolvers.forEach((resolve) => resolve(result));
      if (queuedName !== null) {
        curName = queuedName;
        curKeys = queuedKeys;
        curScope = queuedScope;
        curOnErrors = queuedOnErrors;
        curResolvers = queuedResolvers;
        queuedName = null;
        queuedKeys = [];
        queuedScope = undefined;
        queuedOnErrors = [];
        queuedResolvers = [];
        again = true;
      }
    }
    refreshRunning = false;
  };

  const hydratePreview = async (
    projectName: string,
    episode: number | null,
    options?: { onError?: (err: unknown) => void },
  ): Promise<RefreshProjectResult> => {
    if (!projectName) return "cancelled";
    const signal = AbortSignal.any([projectScope.signal, rotatePreviewScope()]);
    const episodes = episode === null ? undefined : [episode];
    try {
      const response = await API.getWorkspace(projectName, episodes ? { episodes, signal } : { includeEpisodes: false, signal });
      if (signal.aborted) return "cancelled";
      const state = get();
      if (state.currentProjectName !== projectName || state.currentProjectData?.status) return "cancelled";
      if (!state.projectDetailLoading && state.currentProjectData === null) return "cancelled";
      if (state.projectDetailLoading) {
        if (response.summary.needs_repair) return "cancelled";
        if (episode !== null && !hasEpisodeDraft(response.summary.episodes.find((row) => row.episode === episode))) {
          return "cancelled";
        }
      }
      const merged = mergeWorkspaceProject(response, state.currentProjectData);
      const fingerprints = { ...state.assetFingerprints, ...response.asset_fingerprints };
      commitCurrentProject(projectName, merged, undefined, fingerprints, episodes ? { episodes } : { projectWide: false }, false, {
        previewAssets: episodes ? undefined : response.summary.assets,
        migrationReport: response.migration_report,
      });
      return "success";
    } catch (error) {
      if (signal.aborted) return "cancelled";
      if (!get().projectDetailLoading) options?.onError?.(error);
      return "failed";
    }
  };

  const refreshProject = (name: string, options?: RefreshProjectOptions): Promise<RefreshProjectResult> => {
    if (!name) return Promise.resolve("cancelled");
    const invalidateKeys = options?.invalidateKeys ?? [];
    return new Promise<WorkspaceRefreshResult>((resolve) => {
      if (refreshRunning) {
        if (queuedName !== null && queuedName !== name) {
          const { currentProjectName } = get();
          if (queuedName === currentProjectName) {
            resolve("cancelled");
            return;
          }
          const supersededResolvers = queuedResolvers;
          queuedResolvers = [];
          queuedKeys = [];
          queuedScope = undefined;
          queuedName = null;
          queuedOnErrors = [];
          supersededResolvers.forEach((r) => r("cancelled"));
        }
        queuedKeys = [...queuedKeys, ...invalidateKeys];
        queuedScope = queuedName !== null ? mergeScopes(queuedScope, options?.scope) : options?.scope;
        queuedName = name;
        if (options?.onError) {
          queuedOnErrors = [...queuedOnErrors, options.onError];
        }
        queuedResolvers = [...queuedResolvers, resolve];
        return;
      }
      refreshRunning = true;
      void runRefresh(name, invalidateKeys, options?.scope, options?.onError, [resolve]);
    }).then((result) => {
      if (result !== "script-cancelled") return result;
      options?.onScriptCancelledAfterCommit?.();
      return "cancelled";
    });
  };

  return {
    rotateProjectScope,
    rotatePreviewScope,
    hydrateEpisodeWorkspace: hydratePreview,
    hydrateOverviewWorkspace: (name, options) => hydratePreview(name, null, options),
    cancelWorkspacePreviewHydration: () => {
      rotatePreviewScope();
    },
    refreshProject,
  };
}
