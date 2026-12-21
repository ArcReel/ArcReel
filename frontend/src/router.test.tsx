import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Router } from "wouter";
import { memoryLocation } from "wouter/memory-location";
import { API } from "@/api";
import { useAppStore } from "@/stores/app-store";
import { useAssistantStore } from "@/stores/assistant-store";
import { useAuthStore } from "@/stores/auth-store";
import { useConfigStatusStore } from "@/stores/config-status-store";
import { useProjectsStore } from "@/stores/projects-store";
import { createDeferred } from "@/test/deferred";
import { makeWorkspaceResponse } from "@/test/factories";
import { AppRoutes } from "@/router";

vi.mock("@/components/studio/StudioWorkbench", async () => {
  const { useWorkspaceProjection } = await import("@/hooks/useWorkspaceProjection");
  const { useLocation } = await import("wouter");
  const { parseStudioLocation } = await import("@/components/studio/studio-location");
  return {
    StudioWorkbench() {
      const [path] = useLocation();
      const { project, episode } = parseStudioLocation(path, "")!;
      useWorkspaceProjection(project, episode, episode === null);
      return null;
    },
  };
});

function renderAt(path: string) {
  const { hook, searchHook } = memoryLocation({ path });
  return render(
    <Router hook={hook} searchHook={searchHook}>
      <AppRoutes />
    </Router>,
  );
}

function resetStores(): void {
  useAppStore.setState(useAppStore.getInitialState(), true);
  useProjectsStore.setState(useProjectsStore.getInitialState(), true);
  useAssistantStore.setState(useAssistantStore.getInitialState(), true);
}

describe("AppRoutes", () => {
  beforeEach(() => {
    resetStores();
    useAuthStore.setState({ isAuthenticated: true, isLoading: false });
    useConfigStatusStore.setState({ initialized: true });
    vi.restoreAllMocks();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("大厅、资产库与设置来回切换时保留导航和活跃会话轮询", async () => {
    vi.spyOn(API, "listProjects").mockResolvedValue({ projects: [] });
    vi.spyOn(API, "listAssets").mockResolvedValue({ items: [], total: 0, counts: { character: 0, scene: 0, prop: 0 } });
    const sessions = vi.spyOn(API, "listActiveAgentSessions").mockResolvedValue({ sessions: [] });
    renderAt("/app/studio");
    await screen.findByRole("heading", { name: "所有项目" });
    const library = screen.getByRole("link", { name: "素材库" });
    fireEvent.click(library);
    expect(await screen.findByRole("button", { name: "素材" })).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(screen.getByRole("button", { name: "资产" }));
    await screen.findByRole("heading", { name: "资产库" });
    expect(library).toBeVisible();
    expect(library).toHaveAttribute("aria-current", "page");
    const settings = screen.getByRole("link", { name: "全局设置" });
    fireEvent.click(settings);
    await screen.findByRole("combobox", { name: "界面语言" }, { timeout: 4000 });
    expect(settings).toHaveAttribute("aria-current", "page");
    expect(library).not.toHaveAttribute("aria-current");
    fireEvent.click(screen.getByRole("link", { name: "项目" }));
    await screen.findByRole("heading", { name: "所有项目" });
    expect(sessions).toHaveBeenCalledOnce();
  });

  it("直达项目时，认证完成前以可访问的骨架屏占位", () => {
    useAuthStore.setState({ isLoading: true });
    renderAt("/app/studio/demo/source");
    expect(screen.getByRole("status", { name: "加载中…" })).toHaveAttribute("aria-busy", "true");
    expect(screen.queryByText("加载中…")).not.toBeInTheDocument();
  });

  it("直达单集页时并行拉取 workspace 与当前集剧本，快速切集丢弃过期响应", async () => {
    const ws = makeWorkspaceResponse({
      title: "Demo",
      content_mode: "narration",
      style: "Anime",
      episodes: [
        { episode: 1, title: "EP1", script_file: "scripts/episode_1.json", script_status: "generated" },
        { episode: 2, title: "EP2", script_file: "scripts/episode_2.json", script_status: "generated" },
      ],
      characters: {},
      scenes: {},
      props: {},
    });
    const workspace = createDeferred<typeof ws>();
    const broad = createDeferred<typeof ws>();
    const projection = (episode: number) => ({
      ...ws,
      project: {
        ...ws.project,
        episodes: ws.project.episodes.map(({ script_status: _status, ...row }) => row),
      },
      summary: { ...ws.summary, episodes_summary: null, episodes: ws.summary.episodes.filter((row) => row.episode === episode) },
    });
    vi.spyOn(API, "getWorkspace").mockImplementation((_name, options) => {
      if (options?.episodes?.[0] === 2) return Promise.resolve(projection(2));
      return options?.episodes ? workspace.promise : broad.promise;
    });
    const ep1Deferred = createDeferred<Awaited<ReturnType<typeof API.getScript>>>();
    const ep2Deferred = createDeferred<Awaited<ReturnType<typeof API.getScript>>>();
    let ep1Signal: AbortSignal | undefined;
    const getScriptSpy = vi.spyOn(API, "getScript").mockImplementation((_proj, file, options) => {
      if (file === "episode_1.json") {
        ep1Signal = options?.signal;
        return ep1Deferred.promise;
      }
      return ep2Deferred.promise;
    });

    const { hook, navigate } = memoryLocation({ path: "/app/studio/demo/episodes/1" });
    render(
      <Router hook={hook}>
        <AppRoutes />
      </Router>,
    );

    await waitFor(() => {
      expect(API.getWorkspace).toHaveBeenCalledWith("demo", { episodes: [1], signal: expect.any(AbortSignal) });
      expect(getScriptSpy).toHaveBeenCalledWith("demo", "episode_1.json", { speculative: true, onVersion: expect.any(Function), signal: expect.any(AbortSignal) });
    });

    await act(async () => workspace.resolve(projection(1)));
    expect(useProjectsStore.getState().currentProjectData?.status).toBeUndefined();
    expect(useProjectsStore.getState().currentProjectData?.episodes[0].script_status).toBe("generated");
    act(() => navigate("/app/studio/demo/episodes/2"));
    await waitFor(() => {
      expect(getScriptSpy).toHaveBeenCalledWith("demo", "episode_2.json", { signal: expect.any(AbortSignal) });
    });
    expect(useProjectsStore.getState().currentProjectData?.status).toBeUndefined();
    expect(useProjectsStore.getState().currentProjectData?.episodes[0].script_status).toBe("generated");
    expect(useProjectsStore.getState().currentProjectData?.episodes[1].script_status).toBe("generated");
    expect(ep1Signal?.aborted).toBe(true);

    await act(async () => {
      ep2Deferred.resolve({ script: { episode: 2, segments: [] }, revision: 2 } as never);
    });

    await waitFor(() => {
      expect(Object.keys(useProjectsStore.getState().currentScripts)).toEqual(["episode_2.json"]);
      expect(useProjectsStore.getState().activeEpisodeScript.episode).toBe(2);
    });
    await act(async () => broad.resolve(ws));
    expect(getScriptSpy).toHaveBeenCalledTimes(2);
    await act(async () => ep1Deferred.resolve({ script: { episode: 1, segments: [] }, revision: 1 } as never));
    expect(Object.keys(useProjectsStore.getState().currentScripts)).toEqual(["episode_2.json"]);
    expect(useProjectsStore.getState().activeEpisodeScript.episode).toBe(2);
  });

  it.each([true, false])("切到未生成剧本分集后更新状态并清空旧脚本（先切集：%s）", async (switchFirst) => {
    const ws = makeWorkspaceResponse({
      title: "Demo",
      content_mode: "narration",
      style: "Anime",
      episodes: [
        { episode: 1, title: "EP1", script_file: "scripts/episode_1.json", script_status: "generated" },
        { episode: 2, title: "EP2", script_file: "", script_status: "segmented" },
      ],
      characters: {},
      scenes: {},
      props: {},
    });
    const projection = (episode: number) => ({
      ...ws,
      project: {
        ...ws.project,
        episodes: ws.project.episodes.map(({ script_status: _status, ...row }) => row),
      },
      summary: { ...ws.summary, episodes_summary: null, episodes: ws.summary.episodes.filter((row) => row.episode === episode) },
    });
    const broad = createDeferred<typeof ws>();
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, options) => {
      expect(options?.signal).toBeInstanceOf(AbortSignal);
      switch (String(input)) {
        case "/api/v1/projects/demo/workspace?episodes=1": return Response.json(projection(1));
        case "/api/v1/projects/demo/workspace?episodes=2": return Response.json(projection(2));
        case "/api/v1/projects/demo/workspace": return Response.json(await broad.promise);
        case "/api/v1/projects/demo/scripts/episode_1.json":
          return Response.json({ script: { episode: 1, segments: [] }, revision: 1 });
        default: throw new Error(`Unexpected request ${input}`);
      }
    });

    const { hook, navigate } = memoryLocation({ path: "/app/studio/demo/episodes/1" });
    render(<Router hook={hook}><AppRoutes /></Router>);

    await waitFor(() => {
      expect(useProjectsStore.getState().activeEpisodeScript.status).toBe("ready");
      expect(useProjectsStore.getState().activeEpisodeScript.episode).toBe(1);
    });

    if (switchFirst) await act(async () => navigate("/app/studio/demo/episodes/2"));
    const episodeTwoRequests = fetchSpy.mock.calls.filter(([url]) => url === "/api/v1/projects/demo/workspace?episodes=2");
    expect(episodeTwoRequests).toHaveLength(switchFirst ? 1 : 0);
    expect(useProjectsStore.getState().currentProjectData?.episodes[1].script_status).toBe(switchFirst ? "segmented" : undefined);
    await act(async () => broad.reject(new Error("timeout")));
    await waitFor(() => expect(useProjectsStore.getState().projectDetailLoading).toBe(false));
    if (!switchFirst) act(() => navigate("/app/studio/demo/episodes/2"));
    await waitFor(() => {
      expect(useProjectsStore.getState().currentProjectData?.episodes[1].script_status).toBe("segmented");
      expect(useProjectsStore.getState().activeEpisodeScript.episode).toBeNull();
      expect(useProjectsStore.getState().currentScripts).toEqual({});
    });
  });

  it("全量 workspace 先于按集预览失败时丢弃迟到的按集预览", async () => {
    const ws = makeWorkspaceResponse({
      title: "Demo",
      content_mode: "narration",
      style: "Anime",
      episodes: [{ episode: 1, title: "EP1", script_file: "scripts/episode_1.json", script_status: "generated" }],
      characters: {},
      scenes: {},
      props: {},
    });
    const partial = createDeferred<typeof ws>();
    const broad = createDeferred<typeof ws>();
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, options) => {
      expect(options?.signal).toBeInstanceOf(AbortSignal);
      switch (String(input)) {
        case "/api/v1/projects/demo/workspace?episodes=1": return Response.json(await partial.promise);
        case "/api/v1/projects/demo/workspace": return Response.json(await broad.promise);
        case "/api/v1/projects/demo/scripts/episode_1.json":
          return Response.json({ script: { episode: 1, segments: [] }, revision: 1 });
        default: throw new Error(`Unexpected request ${input}`);
      }
    });

    const { hook } = memoryLocation({ path: "/app/studio/demo/episodes/1" });
    render(<Router hook={hook}><AppRoutes /></Router>);

    await act(async () => broad.reject(new Error("boom")));
    await waitFor(() => expect(useProjectsStore.getState().projectDetailLoading).toBe(false));

    await act(async () => partial.resolve({
      ...ws,
      summary: { ...ws.summary, episodes_summary: null },
    }));
    expect(useProjectsStore.getState().currentProjectData).toBeNull();
  });

  it("冷开工作台首页先消费无分集概览预览，全量到达前切到分集也能按集加载且不被迟到全量覆盖", async () => {
    const ws = makeWorkspaceResponse({
      title: "Demo",
      content_mode: "narration",
      style: "Anime",
      episodes: [
        { episode: 1, title: "EP1", script_file: "scripts/episode_1.json", script_status: "generated" },
        { episode: 2, title: "EP2", script_file: "scripts/episode_2.json", script_status: "generated" },
      ],
      characters: {},
      scenes: {},
      props: {},
    });
    const strippedEpisodes = ws.project.episodes.map(({ script_status: _s, status: _st, ...row }) => row);
    const overview = {
      ...ws,
      project: { ...ws.project, episodes: strippedEpisodes },
      summary: { ...ws.summary, episodes: [], episodes_summary: null },
      asset_fingerprints: {},
    };
    const ep2Projection = {
      ...ws,
      project: { ...ws.project, episodes: strippedEpisodes },
      summary: { ...ws.summary, episodes: [ws.summary.episodes[1]], episodes_summary: null, assets: {} },
    };
    const overviewDeferred = createDeferred<typeof ws>();
    const broadDeferred = createDeferred<typeof ws>();
    const getWorkspaceSpy = vi.spyOn(API, "getWorkspace").mockImplementation((_name, options) => {
      if (options?.includeEpisodes === false) return overviewDeferred.promise;
      if (options?.episodes?.[0] === 2) return Promise.resolve(ep2Projection);
      return broadDeferred.promise;
    });
    const getScriptSpy = vi.spyOn(API, "getScript").mockResolvedValue({
      script: { episode: 2, segments: [] } as never,
      revision: 2,
    });

    const { hook, navigate } = memoryLocation({ path: "/app/studio/demo" });
    render(<Router hook={hook}><AppRoutes /></Router>);

    await waitFor(() => {
      expect(getWorkspaceSpy).toHaveBeenCalledWith("demo", {
        includeEpisodes: false,
        signal: expect.any(AbortSignal),
      });
      expect(getWorkspaceSpy).toHaveBeenCalledWith("demo", { signal: expect.any(AbortSignal) });
    });

    await act(async () => overviewDeferred.resolve(overview));
    expect(useProjectsStore.getState().currentProjectData?.title).toBe("Demo");
    expect(useProjectsStore.getState().currentProjectData?.status).toBeUndefined();
    expect(useProjectsStore.getState().projectDetailLoading).toBe(true);

    act(() => navigate("/app/studio/demo/episodes/2"));
    await waitFor(() => {
      expect(getWorkspaceSpy).toHaveBeenCalledWith("demo", { episodes: [2], signal: expect.any(AbortSignal) });
      expect(getScriptSpy).toHaveBeenCalledWith("demo", "episode_2.json", { signal: expect.any(AbortSignal) });
      expect(useProjectsStore.getState().activeEpisodeScript.episode).toBe(2);
      expect(useProjectsStore.getState().activeEpisodeScript.status).toBe("ready");
    });

    await act(async () => broadDeferred.resolve(ws));
    await waitFor(() => expect(useProjectsStore.getState().projectDetailLoading).toBe(false));
    expect(useProjectsStore.getState().currentProjectData?.status?.episodes_summary.total).toBe(2);
    expect(useProjectsStore.getState().activeEpisodeScript.episode).toBe(2);
    expect(Object.keys(useProjectsStore.getState().currentScripts)).toEqual(["episode_2.json"]);
    expect(getScriptSpy).toHaveBeenCalledTimes(1);
  });

  it("快速切换项目：旧项目的迟到响应不覆盖新项目的首屏数据", async () => {
    let resolveA!: (value: Awaited<ReturnType<typeof API.getWorkspace>>) => void;
    const pendingA = new Promise<Awaited<ReturnType<typeof API.getWorkspace>>>((res) => {
      resolveA = res;
    });
    vi.spyOn(API, "getWorkspace").mockImplementation((name) =>
      name === "A"
        ? pendingA
        : Promise.resolve(
            makeWorkspaceResponse({ title: "B-数据", content_mode: "narration", style: "", episodes: [], characters: {} }),
          ),
    );

    const seenTitles: Array<string | undefined> = [];
    const unsubscribe = useProjectsStore.subscribe((s) =>
      seenTitles.push(s.currentProjectData?.title),
    );

    const { hook, navigate } = memoryLocation({ path: "/app/studio/A" });
    render(
      <Router hook={hook}>
        <AppRoutes />
      </Router>,
    );
    await waitFor(() => {
      expect(API.getWorkspace).toHaveBeenCalledWith("A", { signal: expect.any(AbortSignal) });
    });

    act(() => navigate("/app/studio/B"));
    await act(async () => {
      resolveA(
        makeWorkspaceResponse({ title: "A-迟到数据", content_mode: "narration", style: "", episodes: [], characters: {} }),
      );
      await pendingA;
    });

    await waitFor(() => {
      const s = useProjectsStore.getState();
      expect(s.currentProjectName).toBe("B");
      expect(s.currentProjectData?.title).toBe("B-数据");
      expect(s.projectDetailLoading).toBe(false);
    });
    unsubscribe();
    expect(seenTitles).not.toContain("A-迟到数据");
  });

  it.each(["/app/studio", "/app/studio/demo"])(
    "redirects unauthenticated route %s to top-level /login",
    async (path) => {
      useAuthStore.setState({ isAuthenticated: false, isLoading: false });
      renderAt(path);
      expect(await screen.findByTestId("login-page")).toBeInTheDocument();
      expect(screen.queryByRole("heading", { name: "页面未找到" })).not.toBeInTheDocument();
    },
  );

  it("ConfigStatusLoader 挂载后拉取配置状态,未初始化时按退避重试", async () => {
    vi.useFakeTimers();
    useConfigStatusStore.setState(useConfigStatusStore.getInitialState(), true);
    vi.spyOn(API, "getProviders").mockRejectedValue(new Error("backend not ready"));
    vi.spyOn(API, "listCustomProviders").mockRejectedValue(new Error("backend not ready"));
    vi.spyOn(API, "getSystemConfig").mockRejectedValue(new Error("backend not ready"));

    renderAt("/app/studio");

    await vi.advanceTimersByTimeAsync(0);
    expect(API.getProviders).toHaveBeenCalledTimes(1);

    await vi.advanceTimersByTimeAsync(800);
    expect(API.getProviders).toHaveBeenCalledTimes(2);

    await vi.advanceTimersByTimeAsync(1600);
    expect(API.getProviders).toHaveBeenCalledTimes(3);
  });
});
