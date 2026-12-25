import type {
  ArtifactCount,
  EpisodeScript,
  ProjectData,
  ProjectEventSnapshotPayload,
  ProjectSummary,
  WorkflowMigrationReport,
} from "@/types";

export type RefreshProjectResult = "success" | "failed" | "cancelled";

export type ActiveEpisodeScriptStatus = "idle" | "loading" | "ready" | "missing" | "error";

export interface ActiveEpisodeScriptState {
  projectName: string | null;
  episode: number | null;
  scriptFile: string | null;
  status: ActiveEpisodeScriptStatus;
  revision: number | null;
  error: string | null;
  generation: number;
}

export type ProjectRefreshScope = {
  episodes?: number[];
  assets?: boolean;
  projectWide?: boolean;
};

export type WorkspaceRefreshResult = RefreshProjectResult | "script-cancelled";

export interface RefreshProjectOptions {
  onScriptCancelledAfterCommit?: () => void;
  invalidateKeys?: string[];
  onError?: (err: unknown) => void;
  scope?: ProjectRefreshScope;
}

export interface LoadEpisodeScriptOptions {
  force?: boolean;
  background?: boolean;
  speculative?: boolean;
  onError?: (err: unknown) => void;
}

export type ScriptBaseline = ProjectEventSnapshotPayload["episode_script"];

export const IDLE_ACTIVE_SCRIPT: ActiveEpisodeScriptState = {
  projectName: null,
  episode: null,
  scriptFile: null,
  status: "idle",
  revision: null,
  error: null,
  generation: 0,
};

export interface ProjectsState {
  projects: ProjectSummary[];
  projectsSessionVersion: number | null;
  projectsLoading: boolean;

  currentProjectName: string | null;
  currentProjectData: ProjectData | null;
  migrationReport: WorkflowMigrationReport | null;
  previewAssets: Record<string, ArtifactCount> | null;
  currentScripts: Record<string, EpisodeScript>;
  activeEpisodeScript: ActiveEpisodeScriptState;
  projectDetailLoading: boolean;

  projectSnapshotRevisions: Record<string, number>;
  projectWideRevisions: Record<string, number>;
  episodeRevisions: Record<string, number>;
  assetRevisions: Record<string, number>;

  showCreateModal: boolean;
  creatingProject: boolean;

  assetFingerprints: Record<string, number>;

  hasLoadedAnyProject: boolean;

  setProjects: (projects: ProjectSummary[]) => void;
  setProjectsLoading: (loading: boolean) => void;
  setCurrentProject: (
    name: string | null,
    data: ProjectData | null,
    scripts?: Record<string, EpisodeScript>,
    fingerprints?: Record<string, number>,
    scope?: ProjectRefreshScope,
  ) => void;
  setProjectDetailLoading: (loading: boolean) => void;
  setShowCreateModal: (show: boolean) => void;
  setCreatingProject: (creating: boolean) => void;
  updateAssetFingerprints: (fps: Record<string, number>) => void;
  getAssetFingerprint: (path: string) => number | null;
  loadEpisodeScript: (
    projectName: string,
    episode: number,
    scriptFile: string,
    options?: LoadEpisodeScriptOptions,
  ) => Promise<RefreshProjectResult>;
  receiveScriptBaseline: (project: string, proof: ScriptBaseline) => void;
  clearActiveEpisodeScript: () => void;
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
