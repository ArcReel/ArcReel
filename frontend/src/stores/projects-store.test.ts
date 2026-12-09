import { describe, expect, it, beforeEach, afterEach, vi } from "vitest";
import { ApiRequestError } from "@/api/errors";
import { API } from "@/api";
import { useAppStore } from "@/stores/app-store";
import { episodeScriptRevisionKey, useProjectsStore } from "@/stores/projects-store";
import { DEMO_PROJECT_NAME } from "@/onboarding/demo-project";
import type { ProjectData } from "@/types";
import { createDeferred } from "@/test/deferred";
import { makeWorkspaceResponse } from "@/test/factories";

type GetWorkspaceResult = Awaited<ReturnType<typeof API.getWorkspace>>;

function makeProject(title: string): ProjectData {
  return {
    title,
    content_mode: "narration",
    style: "Anime",
    episodes: [],
    characters: {},
    scenes: {},
    props: {},
  };
}

function makeResult(title: string, fingerprints: Record<string, number> = {}): GetWorkspaceResult {
  return makeWorkspaceResponse(makeProject(title), fingerprints);
}

const flush = () => new Promise((r) => setTimeout(r, 0));

describe("projects-store refreshProject & script coordination", () => {
  beforeEach(() => {
    useProjectsStore.setState(useProjectsStore.getInitialState(), true);
    useAppStore.setState(useAppStore.getInitialState(), true);
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("merges an episode projection and falls back to full workspace when the ledger grows or returns 400", async () => {
    const project: ProjectData = {
      ...makeProject("Demo"),
      episodes: [1, 2].map((episode) => ({
        episode,
        title: String(episode),
        script_file: `scripts/episode_${episode}.json`,
        status: "scripted",
        script_status: "generated",
      })),
    };
    const full = makeWorkspaceResponse(project, { "old.png": 1 });
    const partial = makeWorkspaceResponse(project, { "new.png": 2 });
    partial.summary.episodes_summary = null;
    partial.summary.episodes = [{ ...partial.summary.episodes[0], status: "completed" }];
    const fetch = vi.spyOn(API, "getWorkspace").mockResolvedValueOnce(full).mockResolvedValueOnce(partial);
    const scope = { episodes: [1] };
    const store = useProjectsStore.getState();

    expect(await store.refreshProject("demo", { scope })).toBe("success");
    expect(fetch.mock.calls[0]?.[1]?.episodes).toBeUndefined();
    expect(await store.refreshProject("demo", { scope })).toBe("success");
    expect(fetch.mock.calls[1]?.[1]?.episodes).toEqual([1]);
    const current = useProjectsStore.getState();
    expect(current.currentProjectData?.status?.episodes_summary).toEqual({
      total: 2,
      scripted: 2,
      in_production: 0,
      completed: 1,
    });
    expect(current.currentProjectData?.episodes[1].status).toBe("scripted");
    expect(current.assetFingerprints).toEqual({ "old.png": 1, "new.png": 2 });

    const grown = { ...project, episodes: [...project.episodes, { ...project.episodes[0], episode: 3 }] };
    fetch.mockResolvedValueOnce({ ...partial, project: grown }).mockResolvedValueOnce(makeWorkspaceResponse(grown));
    expect(await store.refreshProject("demo", { scope })).toBe("success");
    expect(fetch.mock.calls[2]?.[1]?.episodes).toEqual([1]);
    expect(fetch.mock.calls[3]?.[1]?.episodes).toBeUndefined();
    expect(useProjectsStore.getState().currentProjectData?.episodes).toHaveLength(3);

    fetch.mockRejectedValueOnce(new ApiRequestError("invalid", undefined, 400)).mockResolvedValueOnce(full);
    expect(await store.refreshProject("demo", { scope })).toBe("success");
    expect(fetch.mock.calls[4]?.[1]?.episodes).toEqual([1]);
    expect(fetch.mock.calls[5]?.[1]?.episodes).toBeUndefined();
  });

  it("widens the committed scope when the requested episode is absent from the local ledger", async () => {
    const store = useProjectsStore.getState();
    const response = makeWorkspaceResponse({
      ...makeProject("Demo"),
      episodes: [{ episode: 1, title: "EP1", script_file: "scripts/one.json", script_status: "generated" }],
    });
    vi.spyOn(API, "getWorkspace").mockResolvedValue(response);
    expect(await store.refreshProject("demo")).toBe("success");

    const script = vi.spyOn(API, "getScript").mockResolvedValue({
      script: { episode: 1, segments: [] } as never,
      revision: "r1",
    });
    await store.loadEpisodeScript("demo", 1, "one.json");
    const revision = useProjectsStore.getState().projectWideRevisions.demo;

    expect(await store.refreshProject("demo", { scope: { episodes: [2] } })).toBe("success");
    expect(useProjectsStore.getState().projectWideRevisions.demo).toBe(revision + 1);
    expect(script).toHaveBeenCalledTimes(2);
  });

  it("commits snapshot, fingerprints, and entity invalidations on success; preserves prior state on failure", async () => {
    const fetch = vi.spyOn(API, "getWorkspace").mockResolvedValueOnce(makeResult("Demo", { "a.png": 1 }));
    const ok = await useProjectsStore
      .getState()
      .refreshProject("demo", { invalidateKeys: ["segment:S1", "character:hero"] });
    expect(ok).toBe("success");
    expect(useProjectsStore.getState().currentProjectData?.title).toBe("Demo");
    expect(useProjectsStore.getState().getAssetFingerprint("a.png")).toBe(1);
    expect(useAppStore.getState().getEntityRevision("segment:S1")).toBe(1);
    expect(useAppStore.getState().getEntityRevision("character:hero")).toBe(1);

    const err = new Error("boom");
    fetch.mockRejectedValueOnce(err);
    const onError = vi.fn();
    expect(await useProjectsStore.getState().refreshProject("demo", { onError })).toBe("failed");
    expect(useProjectsStore.getState().currentProjectData?.title).toBe("Demo");
    expect(onError).toHaveBeenCalledWith(err);
  });

  it("coalesces concurrent refreshes, accumulates invalidateKeys, and isolates round outcomes", async () => {
    const d1 = createDeferred<GetWorkspaceResult>();
    const d2 = createDeferred<GetWorkspaceResult>();
    const spy = vi.spyOn(API, "getWorkspace").mockReturnValueOnce(d1.promise).mockReturnValueOnce(d2.promise);

    const store = useProjectsStore.getState();
    const p1 = store.refreshProject("demo", { invalidateKeys: ["segment:S1"] });
    const p2 = store.refreshProject("demo", { invalidateKeys: ["segment:S2"] });
    const p3 = store.refreshProject("demo");
    expect(spy).toHaveBeenCalledTimes(1);

    d1.resolve(makeResult("R1"));
    await flush();
    expect(spy).toHaveBeenCalledTimes(2);

    d2.resolve(makeResult("R2"));
    expect(await Promise.all([p1, p2, p3])).toEqual(["success", "success", "success"]);
    expect(useProjectsStore.getState().currentProjectData?.title).toBe("R2");
    expect(useAppStore.getState().getEntityRevision("segment:S1")).toBe(1);
    expect(useAppStore.getState().getEntityRevision("segment:S2")).toBe(1);

    const d3 = createDeferred<GetWorkspaceResult>();
    const d4 = createDeferred<GetWorkspaceResult>();
    spy.mockReturnValueOnce(d3.promise).mockReturnValueOnce(d4.promise);
    const pMove = store.refreshProject("demo");
    const pSse = store.refreshProject("demo");
    d3.resolve(makeResult("R3"));
    await flush();
    d4.reject(new Error("round2 fail"));
    expect(await Promise.all([pMove, pSse])).toEqual(["success", "failed"]);
    expect(useProjectsStore.getState().currentProjectData?.title).toBe("R3");
  });

  it("supersedes queued refreshes for different projects and protects current project from stale writes", async () => {
    const dA = createDeferred<GetWorkspaceResult>();
    const dC = createDeferred<GetWorkspaceResult>();
    vi.spyOn(API, "getWorkspace").mockReturnValueOnce(dA.promise).mockReturnValueOnce(dC.promise);

    const store = useProjectsStore.getState();
    const pA = store.refreshProject("A");
    const pB = store.refreshProject("B");
    const pC = store.refreshProject("C");

    expect(await pB).toBe("cancelled");
    dA.resolve(makeResult("A-数据"));
    await flush();
    expect(useProjectsStore.getState().currentProjectData?.title).not.toBe("A-数据");

    dC.resolve(makeResult("C-数据"));
    expect(await Promise.all([pA, pC])).toEqual(["cancelled", "success"]);
    expect(useProjectsStore.getState().currentProjectName).toBe("C");
    expect(useProjectsStore.getState().currentProjectData?.title).toBe("C-数据");
  });

  it("rejects stale responses after demo takeover, project switch, or null transition window", async () => {
    const store = useProjectsStore.getState();

    // Demo project takeover
    const dReal = createDeferred<GetWorkspaceResult>();
    const spy = vi.spyOn(API, "getWorkspace").mockReturnValueOnce(dReal.promise);
    const pReal = store.refreshProject("real-project");
    store.setCurrentProject(DEMO_PROJECT_NAME, makeProject("演示"), {}, {});
    dReal.resolve(makeResult("迟到真实"));
    expect(await pReal).toBe("cancelled");
    expect(useProjectsStore.getState().currentProjectName).toBe(DEMO_PROJECT_NAME);

    // Null transition window after loading a project
    store.setCurrentProject("A", makeProject("A-数据"), {}, {});
    store.setCurrentProject(null, null);
    const dNull = createDeferred<GetWorkspaceResult>();
    spy.mockReturnValueOnce(dNull.promise);
    const pNull = store.refreshProject("A");
    dNull.resolve(makeResult("A-迟到"));
    expect(await pNull).toBe("cancelled");
    expect(useProjectsStore.getState().currentProjectName).toBeNull();
  });

  it("aborts in-flight refresh on project switch without invoking onError", async () => {
    useProjectsStore.getState().setCurrentProject("A", makeProject("A-数据"), {}, {});
    let abortedSignal: AbortSignal | undefined;
    vi.spyOn(API, "getWorkspace").mockImplementation(
      (_name, options) =>
        new Promise<GetWorkspaceResult>((_resolve, reject) => {
          abortedSignal = options?.signal;
          options?.signal?.addEventListener("abort", () => {
            reject(new DOMException("Aborted", "AbortError"));
          });
        }),
    );

    const onError = vi.fn();
    const store = useProjectsStore.getState();
    const pA = store.refreshProject("A", { onError });
    store.setCurrentProject("B", makeProject("B-数据"), {}, {});

    expect(await pA).toBe("cancelled");
    expect(abortedSignal?.aborted).toBe(true);
    expect(onError).not.toHaveBeenCalled();
    expect(useProjectsStore.getState().currentProjectName).toBe("B");
  });

  it("preserves current project's queued slot against a stale project's refresh request", async () => {
    useProjectsStore.getState().setCurrentProject("A", makeProject("A-数据"), {}, {});
    const dSseA = createDeferred<GetWorkspaceResult>();
    const dB = createDeferred<GetWorkspaceResult>();
    vi.spyOn(API, "getWorkspace").mockImplementation((name) => (name === "B" ? dB.promise : dSseA.promise));

    const store = useProjectsStore.getState();
    const pSseA = store.refreshProject("A");
    store.setCurrentProject("B", null);
    const pFirstScreenB = store.refreshProject("B");
    const pStaleA = store.refreshProject("A");

    dSseA.resolve(makeResult("A-迟到数据"));
    await flush();
    dB.resolve(makeResult("B-数据"));

    expect(await pFirstScreenB).toBe("success");
    expect(await pSseA).toBe("cancelled");
    expect(await pStaleA).toBe("cancelled");
    expect(useProjectsStore.getState().currentProjectName).toBe("B");
    expect(useProjectsStore.getState().currentProjectData?.title).toBe("B-数据");
  });

  it.each([new Error("script reload failed"), new ApiRequestError("script missing", undefined, 404)])(
    "fails refresh and clears script state when active episode script reload fails (%s)",
    async (failure) => {
      const project = makeWorkspaceResponse({
        ...makeProject("Demo"),
        episodes: [{ episode: 1, title: "EP1", script_file: "scripts/episode_1.json", script_status: "generated" }],
      });
      const store = useProjectsStore.getState();
      store.setCurrentProject("demo", project.project);
      vi.spyOn(API, "getWorkspace").mockResolvedValue(project);
      vi.spyOn(API, "getScript")
        .mockResolvedValueOnce({ script: { episode: 1, segments: [] } as never, revision: "old" })
        .mockRejectedValueOnce(failure)
        .mockResolvedValueOnce({ script: { episode: 1, segments: [] } as never, revision: "new" });

      expect(await store.loadEpisodeScript("demo", 1, "episode_1.json")).toBe("success");
      const onError = vi.fn();
      expect(await store.refreshProject("demo", { onError })).toBe("failed");
      expect(onError).toHaveBeenCalledWith(failure);
      expect(useProjectsStore.getState().activeEpisodeScript.status).toBe("error");
      expect(useProjectsStore.getState().currentScripts).toEqual({});

      expect(await store.refreshProject("demo")).toBe("success");
      expect(useProjectsStore.getState().activeEpisodeScript.revision).toBe("new");
    },
  );

  it("notifies onScriptCancelledAfterCommit when active script is cleared mid-refresh", async () => {
    const project = makeWorkspaceResponse({
      ...makeProject("Demo"),
      episodes: [{ episode: 1, title: "EP1", script_file: "scripts/custom.json", script_status: "generated" }],
    });
    const store = useProjectsStore.getState();
    store.setCurrentProject("demo", project.project);
    const snapshot = { script: { episode: 1, segments: [] } as never, revision: "r1" };
    const reread = createDeferred<typeof snapshot>();
    const started = createDeferred<void>();
    vi.spyOn(API, "getWorkspace").mockResolvedValue(project);
    vi.spyOn(API, "getScript").mockResolvedValueOnce(snapshot).mockImplementationOnce(() => {
      started.resolve();
      return reread.promise;
    });

    await store.loadEpisodeScript("demo", 1, "custom.json");
    const committed = vi.fn();
    const refreshed = store.refreshProject("demo", { onScriptCancelledAfterCommit: committed });
    await started.promise;
    store.clearActiveEpisodeScript();
    reread.resolve(snapshot);

    expect(await refreshed).toBe("cancelled");
    expect(committed).toHaveBeenCalledOnce();
  });

  it("reconciles speculative script reads against SSE baseline and falls back to stat when baseline is late", async () => {
    vi.useFakeTimers();
    try {
      const store = useProjectsStore.getState();
      const project: ProjectData = {
        ...makeProject("Demo"),
        episodes: [{ episode: 1, title: "EP1", script_file: "scripts/episode_1.json", script_status: "generated" }],
      };
      store.setCurrentProject("demo", null);
      const old = { script: { episode: 1, segments: [] } as never, revision: "old" };
      vi.spyOn(API, "getScript")
        .mockImplementationOnce(async (_p, _f, options) => {
          options?.onVersion?.("one");
          return old;
        })
        .mockResolvedValue({ ...old, revision: "new" });
      vi.spyOn(API, "getWorkspace").mockResolvedValue(makeWorkspaceResponse(project));
      const stat = vi.spyOn(API, "getScriptVersion").mockResolvedValue({ file_version: "one" });

      const reading = store.loadEpisodeScript("demo", 1, "episode_1.json", { speculative: true });
      await vi.advanceTimersByTimeAsync(2000);
      expect(stat).not.toHaveBeenCalled();
      expect(await store.refreshProject("demo")).toBe("success");
      await reading;
      expect(stat).toHaveBeenCalledTimes(1);
      expect(useProjectsStore.getState().activeEpisodeScript.revision).toBe("old");

      // Mismatched later baseline invalidates stale degraded read
      vi.mocked(API.getWorkspace).mockRejectedValueOnce(new Error("503"));
      store.receiveScriptBaseline("demo", { episode: 1, filename: "episode_1.json", file_version: "two" });
      expect(useProjectsStore.getState().currentScripts).toEqual({});
      await vi.advanceTimersByTimeAsync(0);
      expect(useProjectsStore.getState().activeEpisodeScript).toMatchObject({ status: "error", error: "503" });

      expect(await store.refreshProject("demo", { scope: { episodes: [1] } })).toBe("success");
      expect(useProjectsStore.getState().activeEpisodeScript.revision).toBe("new");
    } finally {
      vi.useRealTimers();
    }
  });

  it("settles speculative read via arrived SSE baseline even when the pending version probe rejects", async () => {
    vi.useFakeTimers();
    try {
      const store = useProjectsStore.getState();
      store.setCurrentProject("demo", {
        ...makeProject("Demo"),
        episodes: [{ episode: 1, title: "EP1", script_file: "scripts/episode_1.json", script_status: "generated" }],
      });
      const read = vi.spyOn(API, "getScript").mockImplementation(async (_project, _file, options) => {
        options?.onVersion?.("one");
        return { script: { segments: [] } as never, revision: "r1" };
      });
      const probe = createDeferred<{ file_version: string }>();
      vi.spyOn(API, "getScriptVersion").mockReturnValue(probe.promise);

      const reading = store.loadEpisodeScript("demo", 1, "episode_1.json", { speculative: true });
      await vi.advanceTimersByTimeAsync(2000);
      store.receiveScriptBaseline("demo", { episode: 1, filename: "episode_1.json", file_version: "one" });
      probe.reject(new Error("503"));

      expect(await reading).toBe("success");
      expect(useProjectsStore.getState().activeEpisodeScript).toMatchObject({ status: "ready", revision: "r1" });
      expect(read).toHaveBeenCalledTimes(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it("cancels speculative script read when switching episodes and ignores late baseline for the previous episode", async () => {
    const store = useProjectsStore.getState();
    store.setCurrentProject("demo", {
      ...makeProject("Demo"),
      episodes: [1, 2].map((episode) => ({
        episode,
        title: `EP${episode}`,
        script_file: `scripts/episode_${episode}.json`,
        script_status: "generated",
      })),
    });
    const first = createDeferred<void>();
    const read = vi.spyOn(API, "getScript").mockImplementation(async (_p, file, options) => {
      if (file === "episode_1.json") {
        options?.onVersion?.("A-old");
        first.resolve();
      }
      return { script: { segments: [] } as never, revision: file };
    });

    const ep1Read = store.loadEpisodeScript("demo", 1, "episode_1.json", { speculative: true });
    await first.promise;
    await store.loadEpisodeScript("demo", 2, "episode_2.json");
    store.receiveScriptBaseline("demo", { episode: 1, filename: "episode_1.json", file_version: "A-new" });

    expect(await ep1Read).toBe("cancelled");
    expect(Object.keys(useProjectsStore.getState().currentScripts)).toEqual(["episode_2.json"]);
    expect(useProjectsStore.getState().activeEpisodeScript).toMatchObject({
      episode: 2,
      status: "ready",
      revision: "episode_2.json",
    });
    expect(read).toHaveBeenCalledTimes(2);
  });

  it("cancels speculative script read when initial workspace load fails", async () => {
    const store = useProjectsStore.getState();
    store.setCurrentProject("demo", null);
    vi.spyOn(API, "getScript").mockResolvedValue({ script: { episode: 1, segments: [] } as never, revision: "r1" });
    vi.spyOn(API, "getWorkspace").mockRejectedValue(new Error("workspace failed"));

    const read = store.loadEpisodeScript("demo", 1, "episode_1.json", { speculative: true });
    expect(await store.refreshProject("demo")).toBe("failed");
    expect(await read).toBe("cancelled");
    expect(useProjectsStore.getState().currentScripts).toEqual({});
  });

  it("reloads active script when episode binding changes and bumps only that episode's revision", async () => {
    const projectV1: ProjectData = {
      ...makeProject("Demo"),
      episodes: [
        { episode: 1, title: "EP1", script_file: "scripts/episode_1.json", script_status: "generated" },
        { episode: 2, title: "EP2", script_file: "scripts/episode_2.json", script_status: "generated" },
      ],
    };
    const projectV2: ProjectData = {
      ...projectV1,
      episodes: [
        { episode: 1, title: "EP1", script_file: "scripts/episode_1_v2.json", script_status: "generated" },
        { episode: 2, title: "EP2", script_file: "scripts/episode_2.json", script_status: "generated" },
      ],
    };
    const partial = makeWorkspaceResponse(projectV2);
    partial.summary.episodes_summary = null;
    partial.summary.episodes = partial.summary.episodes.filter((row) => row.episode === 1);
    vi.spyOn(API, "getWorkspace").mockResolvedValueOnce(makeWorkspaceResponse(projectV1)).mockResolvedValueOnce(partial);
    expect(await useProjectsStore.getState().refreshProject("demo")).toBe("success");

    vi.spyOn(API, "getScript").mockImplementation((_proj, file) =>
      Promise.resolve({ script: { episode: 1, segments: [], file } as never, revision: `rev:${file}` }),
    );
    expect(await useProjectsStore.getState().loadEpisodeScript("demo", 1, "episode_1.json")).toBe("success");

    const beforeWide = useProjectsStore.getState().projectWideRevisions.demo ?? 0;
    const beforeEp2 = useProjectsStore.getState().episodeRevisions[episodeScriptRevisionKey("demo", 2)] ?? 0;
    expect(await useProjectsStore.getState().refreshProject("demo", { scope: { episodes: [1] } })).toBe("success");

    expect(useProjectsStore.getState().projectWideRevisions.demo ?? 0).toBe(beforeWide);
    expect(useProjectsStore.getState().episodeRevisions[episodeScriptRevisionKey("demo", 2)] ?? 0).toBe(beforeEp2);
    expect(useProjectsStore.getState().episodeRevisions[episodeScriptRevisionKey("demo", 1)]).toBe(1);
    await vi.waitFor(() => {
      expect(Object.keys(useProjectsStore.getState().currentScripts)).toEqual(["episode_1_v2.json"]);
    });
  });

  it("hydrates overview & episode previews, clears previewAssets on full refresh, and rejects previews when needs_repair", async () => {
    const project: ProjectData = {
      ...makeProject("Demo"),
      episodes: [
        { episode: 1, title: "EP1", script_file: "scripts/episode_1.json", script_status: "generated" },
        { episode: 2, title: "EP2", script_file: "scripts/episode_2.json", script_status: "generated" },
      ],
    };
    const full = makeWorkspaceResponse(project, { "reference_videos/E1U1.mp4": 10 });
    full.summary.assets = {
      character: { total: 4, available: 3 },
      scene: { total: 2, available: 1 },
      prop: { total: 1, available: 1 },
      product: { total: 0, available: 0 },
    };
    const overview = {
      ...full,
      project: {
        ...full.project,
        episodes: full.project.episodes.map(({ script_status: _s, status: _st, ...ep }) => ep),
      },
      summary: { ...full.summary, episodes: [], episodes_summary: null },
      asset_fingerprints: {},
    };
    const ep2Preview = {
      ...full,
      project: overview.project,
      summary: { ...full.summary, episodes: [full.summary.episodes[1]], episodes_summary: null, assets: {} },
      asset_fingerprints: { "reference_videos/E2U1.mp4": 20 },
    };
    const fullDeferred = createDeferred<GetWorkspaceResult>();
    const workspaceSpy = vi.spyOn(API, "getWorkspace").mockImplementation((_name, options) => {
      if (options?.includeEpisodes === false) return Promise.resolve(overview);
      if (options?.episodes?.[0] === 2) return Promise.resolve(ep2Preview);
      return fullDeferred.promise;
    });
    const scriptSpy = vi.spyOn(API, "getScript").mockResolvedValue({
      script: { episode: 2, segments: [] } as never,
      revision: "r2",
    });

    const store = useProjectsStore.getState();
    store.setProjectDetailLoading(true);
    store.setCurrentProject("demo", null);
    const fullPromise = store.refreshProject("demo");

    expect(await store.hydrateOverviewWorkspace("demo")).toBe("success");
    expect(useProjectsStore.getState().previewAssets).toEqual(full.summary.assets);
    expect(await store.hydrateEpisodeWorkspace("demo", 2)).toBe("success");
    expect(await store.loadEpisodeScript("demo", 2, "episode_2.json")).toBe("success");

    fullDeferred.resolve(full);
    expect(await fullPromise).toBe("success");
    expect(useProjectsStore.getState().previewAssets).toBeNull();
    expect(useProjectsStore.getState().currentProjectData?.status?.episodes_summary.total).toBe(2);
    expect(scriptSpy).toHaveBeenCalledTimes(1);

    // Discards overview preview when needs_repair=true
    const repairOverview = {
      ...overview,
      summary: { ...overview.summary, needs_repair: true },
    };
    workspaceSpy.mockResolvedValueOnce(repairOverview);
    store.setProjectDetailLoading(true);
    store.setCurrentProject("repair-proj", null);
    expect(await store.hydrateOverviewWorkspace("repair-proj")).toBe("cancelled");
    expect(useProjectsStore.getState().currentProjectData).toBeNull();
  });
});
