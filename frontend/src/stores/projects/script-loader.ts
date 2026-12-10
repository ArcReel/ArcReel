import type { StoreApi } from "zustand";
import { API } from "@/api";
import { ApiRequestError } from "@/api/errors";
import i18n from "@/i18n";
import { isDemoProject } from "@/onboarding/demo-project";
import type { ProjectData } from "@/types";
import { errMsg } from "@/utils/async";
import { useAppStore } from "../app-store";
import {
  IDLE_ACTIVE_SCRIPT,
  type LoadEpisodeScriptOptions,
  type ProjectRefreshScope,
  type ProjectsState,
  type RefreshProjectResult,
  type ScriptBaseline,
} from "./types";
import {
  legacyScriptReadName,
  normalizeScriptFile,
  scopeTouchesEpisode,
  shouldLoadEpisodeScript,
} from "./workspace-projection";

function isNotFoundError(err: unknown): boolean {
  return err instanceof ApiRequestError && err.status === 404;
}

export interface EpisodeScriptLoader {
  getGeneration: () => number;
  rotateScriptScope: () => { signal: AbortSignal; generation: number };
  resetProjectBaseline: () => void;
  loadEpisodeScript: (
    projectName: string,
    episode: number,
    rawScriptFile: string,
    options?: LoadEpisodeScriptOptions,
  ) => Promise<RefreshProjectResult>;
  receiveScriptBaseline: (projectName: string, proof: ScriptBaseline) => void;
  clearActiveEpisodeScript: () => void;
  reconcileActiveEpisodeAfterWorkspace: (
    projectName: string,
    project: ProjectData,
    wasInitialLoad: boolean,
    scope: ProjectRefreshScope | undefined,
    onError: (err: unknown) => void,
  ) => Promise<RefreshProjectResult>;
}

export function createEpisodeScriptLoader(deps: {
  get: StoreApi<ProjectsState>["getState"];
  set: StoreApi<ProjectsState>["setState"];
  subscribe: StoreApi<ProjectsState>["subscribe"];
}): EpisodeScriptLoader {
  const { get, set, subscribe } = deps;

  let scriptScope = new AbortController();
  let scriptGeneration = 0;
  let pendingScript: Promise<RefreshProjectResult> | null = null;
  let baseline: ScriptBaseline;
  let notifyBaseline: (() => void) | undefined;
  let degradedRead: { generation: number; version: string | null } | undefined;

  const episodeBaseline = (episode: number) => (baseline?.episode === episode ? baseline : undefined);

  const rotateScriptScope = () => {
    scriptScope.abort();
    scriptScope = new AbortController();
    scriptGeneration += 1;
    return { signal: scriptScope.signal, generation: scriptGeneration };
  };

  const resetProjectBaseline = () => {
    baseline = undefined;
    degradedRead = undefined;
  };

  const refreshEpisodeBaseline = (projectName: string, episode: number) => {
    const generation = scriptGeneration;
    void get().refreshProject(projectName, {
      scope: { episodes: [episode] },
      onError: (error) => {
        const active = get().activeEpisodeScript;
        if (active.projectName !== projectName || active.episode !== episode || active.generation !== generation) return;
        const message = errMsg(error);
        if (active.status === "loading") {
          set({
            currentScripts: {},
            activeEpisodeScript: { ...active, revision: null, status: "error", error: message },
          });
        }
        useAppStore.getState().pushToast(i18n.t("dashboard:project_sync_failed", { message }), "warning");
      },
    });
  };

  const waitForBaselineOrTimeout = (signal: AbortSignal) =>
    new Promise<void>((resolve) => {
      const finish = () => {
        clearTimeout(timer);
        signal.removeEventListener("abort", finish);
        if (notifyBaseline === finish) notifyBaseline = undefined;
        resolve();
      };
      const timer = setTimeout(finish, 2000);
      signal.addEventListener("abort", finish, { once: true });
      notifyBaseline = finish;
    });

  const waitForProjectData = (signal: AbortSignal) =>
    new Promise<void>((resolve) => {
      const finish = () => {
        unsubscribe();
        signal.removeEventListener("abort", finish);
        resolve();
      };
      const unsubscribe = subscribe((state) => {
        if (state.currentProjectData) finish();
      });
      signal.addEventListener("abort", finish, { once: true });
    });

  const loadEpisodeScript = async (
    projectName: string,
    episode: number,
    rawScriptFile: string,
    options: LoadEpisodeScriptOptions = {},
  ): Promise<RefreshProjectResult> => {
    const scriptFile = normalizeScriptFile(rawScriptFile);
    if (!projectName || !scriptFile || isDemoProject(projectName)) return "cancelled";

    const current = get();
    const active = current.activeEpisodeScript;
    const sameTarget =
      active.projectName === projectName &&
      active.episode === episode &&
      active.scriptFile === scriptFile;

    if (!options.force && sameTarget) {
      if (active.status === "missing") return "success";
      if (active.status === "ready" && scriptFile in current.currentScripts) return "success";
      if (active.status === "loading" && pendingScript) {
        const result = await pendingScript;
        if (result === "failed" && active.generation === scriptGeneration) {
          options.onError?.(new Error(get().activeEpisodeScript.error ?? ""));
        }
        return result;
      }
    }

    const { signal, generation } = rotateScriptScope();
    const keepExisting = sameTarget && scriptFile in current.currentScripts;
    set((s) => ({
      currentScripts: keepExisting ? s.currentScripts : {},
      activeEpisodeScript: {
        projectName,
        episode,
        scriptFile,
        status: "loading",
        revision: keepExisting ? s.activeEpisodeScript.revision : null,
        error: null,
        generation,
      },
    }));

    const read = async (): Promise<RefreshProjectResult> => {
      try {
        const filename = legacyScriptReadName(scriptFile) ?? scriptFile;
        let version: string | null | undefined;
        let snapshot = await API.getScript(projectName, filename, {
          ...(options.speculative && {
            onVersion: (observed: string | null) => {
              version = observed;
            },
          }),
          signal,
          speculative: options.speculative,
        }).catch((err: unknown) => {
          if (isNotFoundError(err) && !options.force) return null;
          throw err;
        });
        if (signal.aborted || generation !== scriptGeneration) return "cancelled";

        if (version !== undefined && !baseline) {
          await waitForBaselineOrTimeout(signal);
        }
        if (signal.aborted) return "cancelled";

        if ((snapshot !== null || version !== undefined) && options.speculative && !get().currentProjectData) {
          await waitForProjectData(signal);
        }
        if (signal.aborted) return "cancelled";

        if (version !== undefined) {
          let currentVersion: string | null;
          if (baseline?.episode === episode && baseline.filename !== filename) {
            refreshEpisodeBaseline(projectName, episode);
            return "cancelled";
          }
          if (baseline?.episode === episode) {
            currentVersion = baseline.file_version;
          } else {
            degradedRead = { generation, version };
            const checkSignal = AbortSignal.any([signal, AbortSignal.timeout(5000)]);
            const latest = await API.getScriptVersion(projectName, filename, checkSignal).catch((error: unknown) => {
              const proof = episodeBaseline(episode);
              if (proof) return proof;
              throw error;
            });
            if (signal.aborted) return "cancelled";
            const received = episodeBaseline(episode);
            if (received && received.filename !== filename) {
              refreshEpisodeBaseline(projectName, episode);
              return "cancelled";
            }
            currentVersion = latest.file_version;
          }
          if (version !== currentVersion) {
            snapshot = await API.getScript(projectName, filename, {
              signal,
              speculative: true,
              onVersion: (observed) => {
                version = observed;
              },
            });
            if (signal.aborted) return "cancelled";
            degradedRead = { generation, version };
          }
        }

        if (snapshot === null) {
          set({
            currentScripts: {},
            activeEpisodeScript: {
              projectName,
              episode,
              scriptFile,
              status: "missing",
              revision: null,
              error: null,
              generation,
            },
          });
          return "success";
        }

        const latest = get();
        if (signal.aborted || generation !== scriptGeneration) return "cancelled";
        const stillTarget =
          latest.currentProjectName === projectName &&
          latest.activeEpisodeScript.projectName === projectName &&
          latest.activeEpisodeScript.episode === episode &&
          latest.activeEpisodeScript.scriptFile === scriptFile &&
          latest.activeEpisodeScript.generation === generation;
        if (!stillTarget) return "cancelled";

        if (latest.currentProjectData) {
          const epMeta = latest.currentProjectData.episodes.find((entry) => entry.episode === episode);
          const bound = normalizeScriptFile(epMeta?.script_file);
          if (!epMeta || !shouldLoadEpisodeScript(epMeta) || bound !== scriptFile) {
            return "cancelled";
          }
        }

        set({
          currentScripts: { [scriptFile]: snapshot.script },
          activeEpisodeScript: {
            projectName,
            episode,
            scriptFile,
            status: "ready",
            revision: snapshot.revision,
            error: null,
            generation,
          },
        });
        return "success";
      } catch (err) {
        if (signal.aborted || generation !== scriptGeneration) return "cancelled";
        const latest = get();
        if (latest.currentProjectName !== projectName || latest.activeEpisodeScript.generation !== generation) {
          return "cancelled";
        }
        const message = err instanceof Error ? err.message : String(err);
        set((s) => ({
          currentScripts: {},
          activeEpisodeScript: {
            ...s.activeEpisodeScript,
            revision: null,
            status: "error",
            error: message,
          },
        }));
        if (!options.speculative) {
          options.onError?.(err);
        }
        return "failed";
      }
    };

    pendingScript = read();
    return pendingScript;
  };

  const receiveScriptBaseline = (projectName: string, proof: ScriptBaseline) => {
    const state = get();
    if (state.currentProjectName !== projectName) return;
    baseline = proof;
    notifyBaseline?.();
    const active = state.activeEpisodeScript;
    if (!proof || proof.episode !== active.episode) return;
    const file = legacyScriptReadName(active.scriptFile ?? "") ?? active.scriptFile;
    const missedCreation = active.status === "missing" && proof.file_version !== null;
    const staleFallback =
      degradedRead?.generation === active.generation &&
      (active.status === "error" || degradedRead.version !== proof.file_version || file !== proof.filename);
    degradedRead = undefined;
    if (missedCreation || staleFallback) {
      rotateScriptScope();
      set({
        currentScripts: {},
        activeEpisodeScript: {
          ...active,
          scriptFile: null,
          revision: null,
          status: "loading",
          generation: scriptGeneration,
        },
      });
      refreshEpisodeBaseline(projectName, proof.episode);
    }
  };

  const clearActiveEpisodeScript = () => {
    const active = get().activeEpisodeScript;
    if (active.projectName && isDemoProject(active.projectName)) return;
    if (isDemoProject(get().currentProjectName)) return;
    rotateScriptScope();
    set((s) => ({
      currentScripts: {},
      activeEpisodeScript: {
        ...IDLE_ACTIVE_SCRIPT,
        projectName: s.currentProjectName,
        generation: scriptGeneration,
      },
    }));
  };

  const reconcileActiveEpisodeAfterWorkspace = async (
    projectName: string,
    project: ProjectData,
    wasInitialLoad: boolean,
    scope: ProjectRefreshScope | undefined,
    onError: (err: unknown) => void,
  ): Promise<RefreshProjectResult> => {
    const active = get().activeEpisodeScript;
    if (active.projectName !== projectName || active.episode === null) return "success";

    const epMeta = project.episodes.find((entry) => entry.episode === active.episode);
    const boundFile = normalizeScriptFile(epMeta?.script_file);
    if (!boundFile || !shouldLoadEpisodeScript(epMeta)) {
      rotateScriptScope();
      set({
        currentScripts: {},
        activeEpisodeScript: {
          projectName,
          episode: active.episode,
          scriptFile: boundFile,
          status: "missing",
          revision: null,
          error: null,
          generation: scriptGeneration,
        },
      });
      if (wasInitialLoad && episodeBaseline(active.episode)?.file_version) {
        refreshEpisodeBaseline(projectName, active.episode);
      }
      return "success";
    }

    if (
      boundFile === active.scriptFile &&
      ((wasInitialLoad && (active.status === "loading" || active.status === "ready" || active.status === "missing")) ||
        !scopeTouchesEpisode(scope, active.episode))
    ) {
      return "success";
    }

    return loadEpisodeScript(projectName, active.episode, boundFile, { force: true, onError });
  };

  return {
    getGeneration: () => scriptGeneration,
    rotateScriptScope,
    resetProjectBaseline,
    loadEpisodeScript,
    receiveScriptBaseline,
    clearActiveEpisodeScript,
    reconcileActiveEpisodeAfterWorkspace,
  };
}
