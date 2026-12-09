import type {
  ArtifactCount,
  EpisodeMeta,
  EpisodeScript,
  ProjectData,
  ProjectStatus,
  WorkspaceResponse,
} from "@/types";
import { hasEpisodeDraft } from "@/utils/episode-display";
import { stripScriptsPrefix } from "@/utils/tasks/task-target";
import {
  IDLE_ACTIVE_SCRIPT,
  type ActiveEpisodeScriptState,
  type ProjectRefreshScope,
  type ProjectsState,
} from "./types";

export function normalizeScriptFile(scriptFile: string | null | undefined): string | null {
  if (!scriptFile) return null;
  const normalized = stripScriptsPrefix(scriptFile).trim();
  return normalized || null;
}

export function canPreviewEpisode(
  episode: EpisodeMeta | undefined,
  active: ActiveEpisodeScriptState,
): boolean {
  if (!episode || !hasEpisodeDraft(episode)) return false;
  if (episode.script_status === "segmented") return true;
  return (
    active.status === "ready" &&
    active.episode === episode.episode &&
    active.scriptFile === normalizeScriptFile(episode.script_file)
  );
}

export function episodeScriptRevisionKey(projectName: string, episode: number): string {
  return `${projectName}::${episode}`;
}

export function legacyScriptReadName(binding: string): string | undefined {
  const parts = binding.split("/");
  if (!parts.includes(".")) return undefined;
  const path = parts.filter((part) => part !== ".");
  if (path[0] === "scripts") path.shift();
  const name = path[0];
  return path.length === 1 && name && name !== ".." && !name.includes("\\") ? name : undefined;
}

export function shouldLoadEpisodeScript(
  episode: { script_file?: string; script_status?: string } | undefined,
): boolean {
  if (!episode) return false;
  const bound = normalizeScriptFile(episode.script_file);
  if (!bound) return false;
  return (
    Boolean(legacyScriptReadName(episode.script_file ?? "")) ||
    (episode.script_status !== "none" && episode.script_status !== "segmented")
  );
}

export function mergeWorkspaceProject(res: WorkspaceResponse, previous?: ProjectData | null): ProjectData {
  const summary = res.summary;
  const byEpisode = new Map(summary.episodes.map((row) => [row.episode, row]));
  const previousRows = new Map(previous?.episodes.map((ep) => [ep.episode, ep]));
  const episodes = (res.project.episodes ?? []).map((ep) => {
    const row = byEpisode.get(ep.episode) ?? previousRows.get(ep.episode);
    if (!row) return ep;
    return {
      ...ep,
      script_status: row.script_status,
      status: row.status,
      item_count: row.item_count,
      duration_seconds: row.duration_seconds,
      needs_replan: row.needs_replan,
      storyboards: row.storyboards,
      videos: row.videos,
    };
  });
  if (summary.episodes_summary === null && !previous?.status) {
    return { ...res.project, episodes, status: undefined };
  }
  const status: ProjectStatus = {
    currency: summary.currency,
    needs_repair: summary.needs_repair,
    repair_reason: summary.repair_reason,
    assets: previous?.status?.assets ?? summary.assets,
    episodes_summary: summary.episodes_summary ?? {
      total: episodes.length,
      scripted: episodes.filter((ep) => ep.script_status === "generated").length,
      in_production: episodes.filter((ep) => ep.status === "in_production").length,
      completed: episodes.filter((ep) => ep.status === "completed").length,
    },
    source_remaining: summary.source_remaining,
  };
  return {
    ...res.project,
    status,
    episodes,
  };
}

export function mergeScopes(
  left: ProjectRefreshScope | undefined,
  right: ProjectRefreshScope | undefined,
): ProjectRefreshScope | undefined {
  if (!left || left.projectWide || !right || right.projectWide) return undefined;
  const episodes = new Set([...(left.episodes ?? []), ...(right.episodes ?? [])]);
  return {
    episodes: episodes.size > 0 ? [...episodes] : undefined,
    assets: Boolean(left.assets || right.assets),
    projectWide: false,
  };
}

export function scopeTouchesEpisode(scope: ProjectRefreshScope | undefined, episode: number): boolean {
  if (!scope || scope.projectWide) return true;
  if (!scope.episodes) return false;
  return scope.episodes.includes(episode);
}

export function scopeTouchesAssets(scope: ProjectRefreshScope | undefined): boolean {
  if (!scope || scope.projectWide) return true;
  return Boolean(scope.assets);
}

export function needsFullWorkspaceFallback(res: WorkspaceResponse, prior: ProjectData | null): boolean {
  if (res.summary.episodes_summary !== null) return false;
  const available = new Set(res.summary.episodes.map((row) => row.episode));
  const ledger = new Map(res.project.episodes.map((ep) => [ep.episode, ep]));
  for (const row of prior?.episodes ?? []) {
    const entry = ledger.get(row.episode);
    if (
      !entry ||
      normalizeScriptFile(entry.script_file) !== normalizeScriptFile(row.script_file) ||
      entry.ledger_status !== row.ledger_status ||
      entry.stale_script_plan_revision !== row.stale_script_plan_revision ||
      entry.stale_script_plan_rebuilt_revision !== row.stale_script_plan_rebuilt_revision
    ) {
      continue;
    }
    if (row.script_status !== undefined && row.status !== undefined) available.add(row.episode);
  }
  return (
    res.project.episodes.some((ep) => !available.has(ep.episode)) ||
    res.summary.needs_repair !== prior?.status?.needs_repair
  );
}

export function buildCommitProjectPatch(
  state: ProjectsState,
  params: {
    name: string | null;
    data: ProjectData | null;
    scripts: Record<string, EpisodeScript> | undefined;
    fingerprints: Record<string, number> | undefined;
    scope: ProjectRefreshScope | undefined;
    projectChanged: boolean;
    scriptGeneration: number;
    previewAssets?: Record<string, ArtifactCount> | null;
  },
): Partial<ProjectsState> {
  const { name, data, scripts, fingerprints, scope, projectChanged, scriptGeneration, previewAssets } = params;
  const nextScripts =
    scripts !== undefined
      ? scripts
      : projectChanged || name === null || data === null
        ? {}
        : state.currentScripts;
  const nextActiveScript =
    projectChanged || name === null
      ? { ...IDLE_ACTIVE_SCRIPT, projectName: name, generation: scriptGeneration }
      : state.activeEpisodeScript;
  const nextPreviewAssets =
    projectChanged || name === null || data === null || Boolean(data.status)
      ? null
      : previewAssets !== undefined
        ? previewAssets
        : state.previewAssets;

  if (name === null || data === null) {
    return {
      currentProjectName: name,
      currentProjectData: data,
      previewAssets: nextPreviewAssets,
      currentScripts: nextScripts,
      activeEpisodeScript: nextActiveScript,
      assetFingerprints: fingerprints ?? state.assetFingerprints,
      hasLoadedAnyProject: state.hasLoadedAnyProject || name !== null,
    };
  }

  const isProjectWide = !scope || Boolean(scope.projectWide);
  const nextProjectSnapshotRevisions = {
    ...state.projectSnapshotRevisions,
    [name]: (state.projectSnapshotRevisions[name] ?? 0) + 1,
  };
  const nextProjectWideRevisions = isProjectWide
    ? {
        ...state.projectWideRevisions,
        [name]: (state.projectWideRevisions[name] ?? 0) + 1,
      }
    : state.projectWideRevisions;
  const nextAssetRevisions = scopeTouchesAssets(scope)
    ? {
        ...state.assetRevisions,
        [name]: (state.assetRevisions[name] ?? 0) + 1,
      }
    : state.assetRevisions;
  let nextEpisodeRevisions = state.episodeRevisions;
  if (scope?.episodes && scope.episodes.length > 0) {
    nextEpisodeRevisions = { ...state.episodeRevisions };
    for (const ep of scope.episodes) {
      const key = episodeScriptRevisionKey(name, ep);
      nextEpisodeRevisions[key] = (nextEpisodeRevisions[key] ?? 0) + 1;
    }
  }

  return {
    currentProjectName: name,
    currentProjectData: data,
    previewAssets: nextPreviewAssets,
    currentScripts: nextScripts,
    activeEpisodeScript: nextActiveScript,
    projectSnapshotRevisions: nextProjectSnapshotRevisions,
    projectWideRevisions: nextProjectWideRevisions,
    episodeRevisions: nextEpisodeRevisions,
    assetRevisions: nextAssetRevisions,
    assetFingerprints: fingerprints ?? state.assetFingerprints,
    hasLoadedAnyProject: state.hasLoadedAnyProject || name !== null,
  };
}
