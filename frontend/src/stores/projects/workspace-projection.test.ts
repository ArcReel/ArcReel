import { describe, expect, it } from "vitest";
import type { ProjectData } from "@/types";
import { makeWorkspaceResponse } from "@/test/factories";
import { IDLE_ACTIVE_SCRIPT, type ProjectsState } from "./types";
import {
  buildCommitProjectPatch,
  canPreviewEpisode,
  episodeScriptRevisionKey,
  legacyScriptReadName,
  mergeScopes,
  mergeWorkspaceProject,
  needsFullWorkspaceFallback,
  normalizeScriptFile,
  scopeTouchesAssets,
  scopeTouchesEpisode,
  shouldLoadEpisodeScript,
} from "./workspace-projection";

function makeProject(title: string, episodes: ProjectData["episodes"] = []): ProjectData {
  return {
    title,
    content_mode: "narration",
    style: "Anime",
    episodes,
    characters: {},
    scenes: {},
    props: {},
  };
}

function makeBaseState(): ProjectsState {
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
    setProjects: () => {},
    setProjectsLoading: () => {},
    setCurrentProject: () => {},
    setProjectDetailLoading: () => {},
    setShowCreateModal: () => {},
    setCreatingProject: () => {},
    updateAssetFingerprints: () => {},
    getAssetFingerprint: () => null,
    loadEpisodeScript: async () => "cancelled",
    receiveScriptBaseline: () => {},
    clearActiveEpisodeScript: () => {},
    hydrateEpisodeWorkspace: async () => "cancelled",
    hydrateOverviewWorkspace: async () => "cancelled",
    cancelWorkspacePreviewHydration: () => {},
    refreshProject: async () => "cancelled",
  };
}

describe("projects workspace-projection (zero-mock pure projections)", () => {
  it("normalizes script bindings and evaluates script load / preview readiness", () => {
    expect(normalizeScriptFile("scripts/episode_1.json")).toBe("episode_1.json");
    expect(normalizeScriptFile("  ")).toBeNull();
    expect(normalizeScriptFile(undefined)).toBeNull();

    expect(legacyScriptReadName("./scripts/ep1.json")).toBe("ep1.json");
    expect(legacyScriptReadName("scripts/ep1.json")).toBeUndefined();
    expect(legacyScriptReadName("./../secret.json")).toBeUndefined();

    expect(shouldLoadEpisodeScript({ script_file: "scripts/ep1.json", script_status: "generated" })).toBe(true);
    expect(shouldLoadEpisodeScript({ script_file: "scripts/ep1.json", script_status: "none" })).toBe(false);
    expect(shouldLoadEpisodeScript({ script_file: "scripts/ep1.json", script_status: "segmented" })).toBe(false);
    expect(shouldLoadEpisodeScript({ script_file: "./ep1.json", script_status: "none" })).toBe(true);

    const readyActive = {
      ...IDLE_ACTIVE_SCRIPT,
      projectName: "demo",
      episode: 1,
      scriptFile: "ep1.json",
      status: "ready" as const,
    };
    expect(
      canPreviewEpisode(
        { episode: 1, title: "EP1", script_file: "scripts/ep1.json", script_status: "generated" },
        readyActive,
      ),
    ).toBe(true);
    expect(
      canPreviewEpisode(
        { episode: 1, title: "EP1", script_file: "scripts/ep2.json", script_status: "generated" },
        readyActive,
      ),
    ).toBe(false);
    expect(
      canPreviewEpisode(
        { episode: 2, title: "EP2", script_file: "scripts/ep2.json", script_status: "segmented" },
        IDLE_ACTIVE_SCRIPT,
      ),
    ).toBe(true);
  });

  it("merges partial workspace summaries while preserving prior untouched episodes and counts", () => {
    const project = makeProject("Demo", [
      { episode: 1, title: "1", script_file: "scripts/ep1.json", status: "scripted", script_status: "generated" },
      { episode: 2, title: "2", script_file: "scripts/ep2.json", status: "in_production", script_status: "generated" },
    ]);
    const full = mergeWorkspaceProject(makeWorkspaceResponse(project), null);
    const partialRes = makeWorkspaceResponse(project);
    partialRes.summary.episodes_summary = null;
    partialRes.summary.episodes = [{ ...partialRes.summary.episodes[0], status: "completed" }];

    const merged = mergeWorkspaceProject(partialRes, full);
    expect(merged.episodes[0].status).toBe("completed");
    expect(merged.episodes[1].status).toBe("in_production");
    expect(merged.status?.episodes_summary).toEqual({
      total: 2,
      scripted: 2,
      in_production: 1,
      completed: 1,
    });
  });

  it("detects when a partial workspace response requires a full workspace fallback", () => {
    const base = makeProject("Demo", [
      { episode: 1, title: "1", script_file: "scripts/ep1.json", status: "scripted", script_status: "generated" },
      { episode: 2, title: "2", script_file: "scripts/ep2.json", status: "scripted", script_status: "generated" },
    ]);
    const prior = mergeWorkspaceProject(makeWorkspaceResponse(base), null);
    const partialOk = makeWorkspaceResponse(base);
    partialOk.summary.episodes_summary = null;
    partialOk.summary.episodes = [partialOk.summary.episodes[0]];
    expect(needsFullWorkspaceFallback(partialOk, prior)).toBe(false);

    const grown = makeWorkspaceResponse({
      ...base,
      episodes: [...base.episodes, { episode: 3, title: "3", script_file: "scripts/ep3.json", script_status: "generated" }],
    });
    grown.summary.episodes_summary = null;
    grown.summary.episodes = [grown.summary.episodes[0]];
    expect(needsFullWorkspaceFallback(grown, prior)).toBe(true);

    const repairFlipped = makeWorkspaceResponse(base);
    repairFlipped.summary.episodes_summary = null;
    repairFlipped.summary.needs_repair = true;
    expect(needsFullWorkspaceFallback(repairFlipped, prior)).toBe(true);
  });

  it("combines refresh scopes and checks episode/asset coverage", () => {
    expect(mergeScopes({ episodes: [1] }, { episodes: [2], assets: true })).toEqual({
      episodes: [1, 2],
      assets: true,
      projectWide: false,
    });
    expect(mergeScopes({ episodes: [1] }, { projectWide: true })).toBeUndefined();
    expect(mergeScopes(undefined, { episodes: [1] })).toBeUndefined();

    expect(scopeTouchesEpisode(undefined, 5)).toBe(true);
    expect(scopeTouchesEpisode({ episodes: [1, 3] }, 3)).toBe(true);
    expect(scopeTouchesEpisode({ episodes: [1, 3] }, 2)).toBe(false);
    expect(scopeTouchesAssets(undefined)).toBe(true);
    expect(scopeTouchesAssets({ episodes: [1] })).toBe(false);
    expect(scopeTouchesAssets({ assets: true })).toBe(true);
  });

  it("computes commit patches and scoped revision counters without mutating prior state", () => {
    const base = makeBaseState();
    const project = makeProject("Demo");

    const nullPatch = buildCommitProjectPatch(base, {
      name: "demo",
      data: null,
      scripts: undefined,
      fingerprints: undefined,
      scope: undefined,
      projectChanged: true,
      scriptGeneration: 1,
    });
    expect(nullPatch.projectSnapshotRevisions).toBeUndefined();
    expect(nullPatch.hasLoadedAnyProject).toBe(true);

    const scopedPatch = buildCommitProjectPatch(base, {
      name: "demo",
      data: project,
      scripts: undefined,
      fingerprints: { "a.png": 1 },
      scope: { episodes: [1], assets: false },
      projectChanged: true,
      scriptGeneration: 2,
    });
    expect(scopedPatch.projectSnapshotRevisions).toEqual({ demo: 1 });
    expect(scopedPatch.projectWideRevisions).toEqual({});
    expect(scopedPatch.assetRevisions).toEqual({});
    expect(scopedPatch.episodeRevisions).toEqual({ [episodeScriptRevisionKey("demo", 1)]: 1 });

    const widePatch = buildCommitProjectPatch(
      { ...base, ...scopedPatch } as ProjectsState,
      {
        name: "demo",
        data: project,
        scripts: undefined,
        fingerprints: undefined,
        scope: undefined,
        projectChanged: false,
        scriptGeneration: 2,
      },
    );
    expect(widePatch.projectSnapshotRevisions).toEqual({ demo: 2 });
    expect(widePatch.projectWideRevisions).toEqual({ demo: 1 });
    expect(widePatch.assetRevisions).toEqual({ demo: 1 });
  });
});
