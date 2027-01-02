import { lazy, Profiler } from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Route, Router, Switch } from "wouter";
import { memoryLocation } from "wouter/memory-location";
import { API, ApiRequestError } from "@/api";
import { LazyBoundary } from "@/components/shared/LazyBoundary";
import { LeaveGuardProvider } from "@/components/shared/edit-unit/LeaveGuard";
import { useAppStore } from "@/stores/app-store";
import { composerDraftKey, useAssistantStore } from "@/stores/assistant-store";
import { useProjectsStore } from "@/stores/projects-store";
import { defaultTaskStats } from "@/stores/tasks-store";
import { useConfigStatusStore } from "@/stores/config-status-store";
import { useOnboardingStore } from "@/stores/onboarding-store";
import i18n from "@/test/i18n";
import { createDeferred } from "@/test/deferred";
import { makeWorkspaceResponse } from "@/test/factories";
import * as dateFormat from "@/utils/date-format";
import type { ProjectData, ProjectSummary } from "@/types";
import { GlobalShell } from "./shared/GlobalShell";
import { StudioLobbySkeleton } from "./shared/StudioSkeleton";
import { StudioLobby } from "./StudioLobby";

const emptyProject = (title: string): ProjectData => ({
  title, content_mode: "drama", style: "", characters: {}, episodes: [],
});

const summary = (name: string, title: string, episodes?: number[]): ProjectSummary => ({
  name,
  title,
  style: "",
  thumbnail: null,
  status: episodes ? {
    assets: {}, needs_repair: false, repair_reason: null, source_remaining: false,
    episodes_summary: { total: episodes.length, scripted: 0, in_production: 0, completed: 0 },
    pipeline: {
      episode_order: episodes, state: "draft", shots: 0, assets: { ready: 0, total: 0 }, storyboards: { ready: 0, total: 0 },
      videos: { ready: 0, total: 0 }, edit: { clips: 0, video_clips: 0 }, next_step: { kind: "script", count: episodes.length },
    },
  } : {},
  last_activity_at: null,
});

beforeEach(() => {
  useProjectsStore.setState(useProjectsStore.getInitialState(), true);
  useAssistantStore.setState(useAssistantStore.getInitialState(), true);
  useConfigStatusStore.setState({ initialized: true, isEmbeddedAgentConfigured: true, isComplete: true });
  vi.spyOn(API, "listActiveAgentSessions").mockResolvedValue({ sessions: [] });
  vi.spyOn(API, "listTasks").mockResolvedValue({ items: [], total: 0, page: 1, page_size: 200 });
  vi.spyOn(API, "getTaskStats").mockResolvedValue({ stats: defaultTaskStats });
  vi.spyOn(API, "getActiveTasks").mockResolvedValue({ items: [], truncated: false });
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

async function openLobby() {
  const router = memoryLocation({ path: "/app/studio", record: true });
  await act(async () => {
    render(<Router hook={router.hook}><LeaveGuardProvider><GlobalShell><StudioLobby /></GlobalShell></LeaveGuardProvider></Router>);
  });
  return router;
}

async function fillBasics(title: string) {
  fireEvent.click(await screen.findByRole("button", { name: "新建项目" }));
  const dialog = await screen.findByRole("dialog");
  fireEvent.change(within(dialog).getByLabelText("项目标题"), { target: { value: title } });
  return dialog;
}

it("窄屏将全局导航移到底部，切换页面时同步标题和当前选项", async () => {
  const media = Object.assign(new EventTarget(), { matches: false });
  vi.stubGlobal("matchMedia", (query: string) => query === "(max-width: 767px)" ? media : new EventTarget());
  vi.spyOn(API, "listProjects").mockResolvedValue({ projects: [] });
  useConfigStatusStore.setState({ isComplete: false });
  const router = await openLobby();
  const header = within(screen.getByTestId("lobby-topbar"));
  expect(screen.queryByTestId("mobile-global-nav")).not.toBeInTheDocument();
  expect(header.getByRole("link", { name: "项目" })).toHaveAttribute("aria-current", "page");
  expect(header.getByRole("link", { name: "全局设置" })).toBeVisible();

  media.matches = true;
  act(() => { media.dispatchEvent(new Event("change")); });
  const dock = within(screen.getByTestId("mobile-global-nav"));
  expect(header.queryByRole("navigation")).not.toBeInTheDocument();
  expect(header.queryByRole("link", { name: "全局设置" })).not.toBeInTheDocument();
  expect(header.getByText("项目")).toBeVisible();
  expect(dock.getByRole("img", { name: "配置不完整" })).toBeVisible();
  for (const [name, path] of [["素材库", "/app/assets"], ["设置", "/app/settings"], ["项目", "/app/studio"]]) {
    const link = dock.getByRole("link", { name });
    fireEvent.click(link);
    expect(router.history.at(-1)).toBe(path);
    expect(link).toHaveAttribute("aria-current", "page");
    expect(header.getByText(name)).toBeVisible();
  }
});

it("大厅首次加载时等译文就绪再显示标题", () => {
  vi.spyOn(i18n, "loadNamespaces").mockReturnValue(new Promise(() => {}));
  const loading = vi.spyOn(i18n, "hasLoadedNamespace").mockReturnValue(false);
  const { rerender } = render(<StudioLobbySkeleton />);
  expect(screen.queryByRole("heading")).not.toBeInTheDocument();

  loading.mockRestore();
  rerender(<StudioLobbySkeleton />);
  expect(screen.getByRole("heading", { name: "所有项目" })).toBeVisible();
});

it("返回大厅时立即显示上次的卡片，随后替换为新列表", async () => {
  vi.spyOn(API, "listProjects")
    .mockResolvedValueOnce({ projects: [summary("demo", "旧标题")] })
    .mockResolvedValueOnce({ projects: [summary("demo", "新标题")] });
  const lobby = <LeaveGuardProvider><StudioLobby /></LeaveGuardProvider>;
  const first = render(lobby);
  await screen.findByText("旧标题");
  first.unmount();

  render(lobby);
  expect(screen.getByText("旧标题")).toBeVisible();
  expect(screen.queryByRole("status", { name: "加载中…" })).not.toBeInTheDocument();
  expect(await screen.findByText("新标题")).toBeVisible();
});

it("区分项目列表加载、失败和空列表，重试后清除失败信息", async () => {
  vi.spyOn(API, "listProjects").mockRejectedValueOnce(new Error("网络中断")).mockResolvedValue({ projects: [] });
  await openLobby();
  expect(await screen.findByRole("alert")).toHaveTextContent("项目列表加载失败：网络中断");
  expect(screen.queryByText("还没有项目")).not.toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "重试" }));
  expect(await screen.findByText("还没有项目")).toBeInTheDocument();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

it("重命名请求未完成时锁定标题，失败后可继续修改", async () => {
  vi.spyOn(API, "listProjects").mockResolvedValue({ projects: [summary("old", "旧稿")] });
  const update = createDeferred<Awaited<ReturnType<typeof API.updateProject>>>();
  vi.spyOn(API, "updateProject").mockReturnValue(update.promise);
  const user = userEvent.setup();
  await openLobby();
  await user.click(screen.getByRole("button", { name: "「旧稿」的更多操作" }));
  await user.click(await screen.findByRole("menuitem", { name: "重命名" }));
  const title = await screen.findByLabelText("项目标题");
  fireEvent.change(title, { target: { value: "新稿" } });
  await user.click(screen.getByRole("button", { name: "保存" }));
  expect(API.updateProject).toHaveBeenCalledWith("old", { title: "新稿" });
  expect(title).toBeDisabled();
  await act(async () => update.reject(new Error("offline")));
  expect(title).toBeEnabled();
  expect(title).toHaveValue("新稿");
});

it("删除已写入但列表超时时可以重试，迟到的旧卡片不会重新出现", async () => {
  const stale = createDeferred<{ projects: ProjectSummary[] }>();
  vi.spyOn(API, "listProjects")
    .mockResolvedValueOnce({ projects: [summary("old", "旧稿")] })
    .mockReturnValueOnce(stale.promise)
    .mockResolvedValue({ projects: [] });
  const remove = vi.spyOn(API, "deleteProject").mockResolvedValue({ success: true });
  const user = userEvent.setup();
  await openLobby();
  await user.click(screen.getByRole("button", { name: "「旧稿」的更多操作" }));
  await user.click(await screen.findByRole("menuitem", { name: "删除" }));
  const confirm = await screen.findByRole("button", { name: "删除项目" });
  vi.useFakeTimers();
  try {
    await act(async () => fireEvent.click(confirm));
    await act(async () => vi.advanceTimersByTimeAsync(10_000));
  } finally {
    vi.useRealTimers();
  }
  expect(await screen.findByRole("alert")).toHaveTextContent("请求超时");
  expect(screen.queryByText("旧稿")).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "重试" }));
  expect(await screen.findByText("还没有项目")).toBeVisible();
  await act(async () => stale.resolve({ projects: [summary("old", "旧稿")] }));
  expect(screen.queryByText("旧稿")).not.toBeInTheDocument();
  expect(remove).toHaveBeenCalledOnce();
});

it("没有活跃会话时也能从顶栏打开 Agent 列表", async () => {
  vi.spyOn(API, "listProjects").mockResolvedValue({ projects: [] });
  await openLobby();
  fireEvent.click(screen.getByRole("button", { name: /^Agent ·/ }));
  const popup = await screen.findByRole("dialog", { name: "进行中的 Agent 会话" });
  expect(within(popup).getByText("当前没有运行中的 Agent 会话")).toBeVisible();
});

it("只按项目名搜索；同名会话按各自项目直达会话", async () => {
  vi.mocked(API.getActiveTasks).mockReturnValue(new Promise(() => {}));
  vi.spyOn(API, "listProjects").mockResolvedValue({
    projects: [summary("night-a", "夜巡"), summary("night-b", "夜巡", [8, 3]), summary("sun", "白昼")],
  });
  vi.mocked(API.listActiveAgentSessions).mockResolvedValue({
    sessions: [
      { id: "s-a", episode_id: null, project_name: "night-a", title: "改稿", status: "running", attention: null, updated_at: "" },
      { id: "s-b", episode_id: 3, project_name: "night-b", title: "改稿", status: "running", attention: "approval", updated_at: "" },
      { id: "s-d", episode_id: null, project_name: "new", title: "新稿", status: "running", attention: null, updated_at: "" },
      { id: "idle", episode_id: null, project_name: "sun", title: "草稿", status: "idle", attention: null, updated_at: "" },
      { id: "s-c", episode_id: 1, project_name: "sun", title: "构思", status: "error", attention: null, updated_at: "" },
    ],
  });
  const router = await openLobby();

  const hero = screen.getByRole("link", { name: /继续创作/ });
  expect(within(hero).getByRole("heading")).toHaveTextContent(/^夜巡$/);
  expect(within(hero).getByText("night-a")).toBeVisible();
  const user = userEvent.setup();
  await user.click(screen.getByRole("combobox", { name: "项目排序" }));
  await user.click(await screen.findByRole("option", { name: "最早活动" }));
  expect(within(screen.getByRole("list", { name: "项目" })).getAllByRole("heading")[0]).toHaveTextContent("白昼");
  fireEvent.keyDown(window, { key: "k", metaKey: true });
  expect(screen.getByRole("searchbox")).toHaveFocus();
  fireEvent.change(screen.getByRole("searchbox", { name: "按项目名搜索" }), { target: { value: "night" } });
  expect(screen.queryByRole("link", { name: /继续创作/ })).not.toBeInTheDocument();
  expect(screen.getByText("没有名称包含「night」的项目")).toBeInTheDocument();
  fireEvent.change(screen.getByRole("searchbox", { name: "按项目名搜索" }), { target: { value: "夜" } });
  expect(within(screen.getByRole("list", { name: "项目" })).getAllByRole("listitem")).toHaveLength(2);

  expect(screen.queryByRole("link", { name: "已删除项目" })).not.toBeInTheDocument();
  const agent = await screen.findByRole("button", { name: "Agent · 运行中 2 · 等你确认 1" });
  for (const status of ["运行中 2", "等你确认 1"]) expect(within(agent).getByText(status)).toBeVisible();
  fireEvent.click(agent);
  const rows = within(await screen.findByTestId("lobby-agents-popover")).getAllByRole("button");
  expect(rows.map((row) => row.textContent)).toEqual([
    expect.stringContaining("夜巡（night-a） · 运行中"),
    expect.stringContaining("夜巡（night-b） · 等你确认"),
    expect.stringContaining("new · 运行中"),
  ]);
  expect(rows[1]).toHaveTextContent("第 2 集 · 改稿");
  fireEvent.click(rows[1]!);
  expect(router.history.at(-1)).toBe("/app/studio/night-b/episodes/3/script?session=s-b");
});

it("空弹窗可直接关闭，粘贴原文后按 Escape 可继续编辑，明确放弃才关闭", async () => {
  vi.spyOn(API, "listProjects").mockResolvedValue({ projects: [] });
  const create = vi.spyOn(API, "createProject");
  const user = userEvent.setup();
  await openLobby();
  await user.click(screen.getByRole("button", { name: "新建项目" }));
  await user.click(await screen.findByRole("button", { name: "取消" }));
  await user.click(screen.getByRole("button", { name: "新建项目" }));
  await user.type(screen.getByLabelText("项目标题"), "夜色");
  await user.click(screen.getByLabelText("原文"));
  await user.paste("第一章 夜色");
  await user.click(screen.getByRole("radio", { name: /^已有剧本/ }));
  expect(screen.getByRole("radio", { name: /剧情演绎/ })).toBeChecked();
  await user.click(screen.getByRole("radio", { name: /旁白/ }));
  fireEvent.change(screen.getByLabelText("原文"), { target: { value: "外景 雨夜" } });
  await user.click(screen.getByRole("radio", { name: /一句灵感/ }));
  await user.type(screen.getByLabelText("你的灵感"), "未来来信");
  await user.click(screen.getByRole("radio", { name: /空白项目/ }));
  await user.click(screen.getByRole("radio", { name: /一句灵感/ }));
  expect(screen.getByRole("radio", { name: /旁白/ })).toBeChecked();
  expect(screen.getByLabelText("你的灵感")).toHaveValue("未来来信");
  await user.click(screen.getByRole("radio", { name: /^小说/ }));
  expect(screen.getByLabelText("原文")).toHaveValue("第一章 夜色");
  await user.keyboard("{Escape}");

  const leave = within(await screen.findByRole("alertdialog"));
  expect(leave.queryByRole("button", { name: "保存并离开" })).not.toBeInTheDocument();
  await user.click(leave.getByRole("button", { name: "继续编辑" }));
  expect(screen.getByLabelText("原文")).toHaveValue("第一章 夜色");
  expect(screen.getByLabelText("项目标题")).toHaveValue("夜色");
  await user.click(screen.getByRole("button", { name: "关闭" }));
  await user.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "放弃修改" }));
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(create).not.toHaveBeenCalled();
});

it("填写灵感后去配置 Agent 要先放弃草稿，不会创建项目", async () => {
  vi.spyOn(API, "listProjects").mockResolvedValue({ projects: [] });
  const create = vi.spyOn(API, "createProject");
  useConfigStatusStore.setState({ isEmbeddedAgentConfigured: false });
  const router = await openLobby();
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: "新建项目" }));
  await user.click(await screen.findByRole("radio", { name: /一句灵感/ }));
  await user.click(screen.getByLabelText("你的灵感"));
  await user.paste("替未来寄信的快递员");
  await user.click(screen.getByRole("link", { name: "配置 Agent" }));

  expect(router.history.at(-1)).toBe("/app/studio");
  await user.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "放弃修改" }));
  expect(router.history.at(-1)).toBe("/app/settings?section=arcreel-agent");
  expect(create).not.toHaveBeenCalled();
});

it("别的项目加载期间建好首集，返回大厅可看到新项目和下一步，创建弹窗已关闭", async () => {
  const router = memoryLocation({ path: "/app/studio", record: true });
  const Workbench = lazy(() => new Promise<never>(() => {}));
  const episode = createDeferred<{ episode: number }>();
  const list = vi.spyOn(API, "listProjects").mockResolvedValue({ projects: [] });
  vi.spyOn(API, "createProject").mockResolvedValue({ success: true, name: "night", project: emptyProject("夜巡") });
  vi.spyOn(API, "createEpisode").mockReturnValue(episode.promise);
  render(
    <Router hook={router.hook}>
      <LeaveGuardProvider>
        <LazyBoundary variant="screen">
          <Switch>
            <Route path="/app/studio" component={StudioLobby} />
            <Route path="/app/studio/:project" component={Workbench} />
          </Switch>
        </LazyBoundary>
      </LeaveGuardProvider>
    </Router>,
  );
  const dialog = await fillBasics("夜巡");
  fireEvent.click(within(dialog).getByRole("radio", { name: /空白项目/ }));
  await act(async () => fireEvent.click(within(dialog).getByRole("button", { name: "创建空白项目" })));
  await act(async () => router.navigate("/app/studio/old"));
  expect(dialog).not.toBeVisible();

  const card = summary("night", "夜巡", [1]);
  list.mockResolvedValue({ projects: [card] });
  await act(async () => episode.resolve({ episode: 1 }));
  expect(router.history.at(-1)).toBe("/app/studio/old");
  await act(async () => router.navigate("/app/studio"));
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(await screen.findByRole("link", { name: /夜巡/ })).toHaveTextContent("编写脚本 · 1 集");
});

it.each(["替未来寄信的快递员", ""])("灵感「%s」建第 1 集并只预填新会话，不替创作者发送", async (idea) => {
  vi.spyOn(API, "listProjects").mockResolvedValue({ projects: [summary("old", "旧项目")] });
  const create = vi.spyOn(API, "createProject").mockResolvedValue({ success: true, name: "idea", project: emptyProject("送信人") });
  const episode = vi.spyOn(API, "createEpisode").mockResolvedValue({ episode: 1 });
  const send = vi.spyOn(API, "sendAssistantMessage");
  const router = await openLobby();

  const dialog = await fillBasics("送信人");
  fireEvent.click(within(dialog).getByRole("radio", { name: /一句灵感/ }));
  if (idea) fireEvent.change(within(dialog).getByLabelText("你的灵感"), { target: { value: idea } });
  await act(async () => fireEvent.click(within(dialog).getByRole("button", { name: "创建并开始构思" })));

  expect(create).toHaveBeenCalledWith(expect.objectContaining({ from_idea: true, content_mode: "drama" }));
  expect(episode).toHaveBeenCalledWith("idea", { if_empty: true });
  expect(send).not.toHaveBeenCalled();
  expect(useAssistantStore.getState().composerDrafts[composerDraftKey("idea", null)]?.text).toContain(idea || "送信人");
  expect(useAssistantStore.getState().composerDrafts[composerDraftKey("idea", null)]?.references).toEqual([]);
  expect(router.history.at(-1)).toBe("/app/studio/idea/episodes/1/script?session=new");
});

it("原文导入失败后重试沿用已建项目，成功后落到整本原文", async () => {
  vi.spyOn(API, "listProjects").mockResolvedValue({ projects: [summary("old", "旧项目")] });
  const project = emptyProject("长篇");
  const create = vi.spyOn(API, "createProject").mockResolvedValue({ success: true, name: "book", project });
  vi.spyOn(API, "getWorkspace").mockResolvedValue(makeWorkspaceResponse(project));
  const upload = vi.spyOn(API, "uploadFile")
    .mockRejectedValueOnce(new ApiRequestError("请求过于频繁", undefined, 429))
    .mockResolvedValue({ success: true });
  const router = await openLobby();

  const dialog = await fillBasics("长篇");
  fireEvent.change(within(dialog).getByLabelText("原文"), { target: { value: "第一章 夜色" } });
  await act(async () => fireEvent.click(within(dialog).getByRole("button", { name: "创建并导入小说" })));
  expect(within(dialog).getByRole("alert")).toHaveTextContent("项目已创建，但原文没有导入：请求过于频繁");

  await act(async () => fireEvent.click(within(dialog).getByRole("button", { name: "重试" })));
  expect(create).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
    content_mode: "drama", generation_mode: "storyboard", source_type: "novel",
  }));
  expect(upload).toHaveBeenCalledTimes(2);
  expect(upload.mock.calls[1]?.slice(0, 2)).toEqual(["book", "source"]);
  expect(upload.mock.calls[1]?.[4]).toMatchObject({ sourceKind: "novel" });
  expect(router.history.at(-1)).toBe("/app/studio/book");
});

it("空大厅可直接打开零成本示例项目，失败时提示原因", async () => {
  vi.spyOn(API, "listProjects").mockResolvedValue({ projects: [] });
  const open = vi.spyOn(API, "openSampleProject")
    .mockRejectedValueOnce(new ApiRequestError("磁盘已满", undefined, 500))
    .mockResolvedValue({ name: "arcreel-sample-zh", created: true });
  vi.spyOn(API, "getOnboardingProgress").mockResolvedValue({ sample_project: "arcreel-sample-zh", first_project: null, has_project: false, first_creation: false });
  const router = await openLobby();

  const sample = await screen.findByRole("button", { name: "打开示例项目" });
  await act(async () => fireEvent.click(sample));
  expect(useAppStore.getState().toast).toMatchObject({ text: "示例项目打开失败：磁盘已满", tone: "error" });
  await act(async () => fireEvent.click(sample));
  expect(open).toHaveBeenLastCalledWith("zh");
  expect(router.history.at(-1)).toBe("/app/studio/arcreel-sample-zh");
});

it("设置页请求新建首个项目时，大厅直接打开新建弹窗且默认剧情", async () => {
  vi.spyOn(API, "listProjects").mockResolvedValue({ projects: [] });
  useOnboardingStore.setState({ newProjectRequested: true });
  await openLobby();
  const dialog = await screen.findByRole("dialog");
  expect(within(dialog).getByRole("radio", { name: /剧情/ })).toBeChecked();
  expect(useOnboardingStore.getState().newProjectRequested).toBe(false);
});

class FakeLobbyIntersectionObserver {
  static instances: FakeLobbyIntersectionObserver[] = [];
  readonly callback: IntersectionObserverCallback;
  connected = false;
  constructor(callback: IntersectionObserverCallback) {
    this.callback = callback;
    FakeLobbyIntersectionObserver.instances.push(this);
  }
  observe() { this.connected = true; }
  unobserve() {}
  disconnect() { this.connected = false; }
  static intersectAll() {
    for (const observer of FakeLobbyIntersectionObserver.instances.filter((item) => item.connected)) {
      observer.callback([{ isIntersecting: true } as IntersectionObserverEntry], observer as unknown as IntersectionObserver);
    }
  }
}

describe("StudioLobby 大规模渲染与惰性菜单回归保护", () => {
  it("200 个项目默认零 eager DropdownMenu，渐进渲染，排序和搜索保持精确顺序且远端匹配立即可见", async () => {
    FakeLobbyIntersectionObserver.instances = [];
    vi.stubGlobal("IntersectionObserver", FakeLobbyIntersectionObserver);

    const projects = Array.from({ length: 200 }, (_, i) => {
      const idx = String(i + 1).padStart(3, "0");
      return summary(`proj-${idx}`, `短剧 ${idx}`, [1]);
    });
    vi.spyOn(API, "listProjects").mockResolvedValue({ projects });

    const commits: Array<{ phase: string; actualDuration: number }> = [];
    const router = memoryLocation({ path: "/app/studio", record: true });
    await act(async () => {
      render(
        <Router hook={router.hook}>
          <LeaveGuardProvider>
            <Profiler id="studio-lobby" onRender={(_id, phase, actualDuration) => { commits.push({ phase, actualDuration }); }}>
              <StudioLobby />
            </Profiler>
          </LeaveGuardProvider>
        </Router>,
      );
    });

    // 1 张 Hero + 首批 24 张网格卡，远少于 200 张
    const list = screen.getByRole("list", { name: "项目" });
    expect(within(list).getAllByRole("listitem")).toHaveLength(24);
    expect(document.querySelectorAll("article")).toHaveLength(25);
    // 零 eager DropdownMenu trigger
    expect(document.querySelectorAll('[data-slot="dropdown-menu-trigger"], [aria-haspopup="menu"]')).toHaveLength(0);
    expect(commits.length).toBeGreaterThan(0);

    // 滚动触发哨兵加载下一批
    act(() => FakeLobbyIntersectionObserver.intersectAll());
    expect(within(list).getAllByRole("listitem")).toHaveLength(48);

    // 切换排序：最早活动 -> 首项为 短剧 200，同时重置批次窗口避免一次挂载全部 200 张
    const user = userEvent.setup();
    await user.click(screen.getByRole("combobox", { name: "项目排序" }));
    await user.click(await screen.findByRole("option", { name: "最早活动" }));
    const oldestHeadings = within(screen.getByRole("list", { name: "项目" })).getAllByRole("heading");
    expect(oldestHeadings).toHaveLength(24);
    expect(oldestHeadings[0]).toHaveTextContent("短剧 200");

    // 切换排序：按名称 -> 精确按标题升序（Hero 为 短剧 001，列表首项为 短剧 002）
    await user.click(screen.getByRole("combobox", { name: "项目排序" }));
    await user.click(await screen.findByRole("option", { name: "按名称" }));
    const titleHeadings = within(screen.getByRole("list", { name: "项目" })).getAllByRole("heading");
    expect(titleHeadings).toHaveLength(24);
    expect(titleHeadings[0]).toHaveTextContent("短剧 002");

    // 搜索能直接命中尚未滚动加载的远端项目（短剧 185）
    const searchInput = screen.getByRole("searchbox", { name: "按项目名搜索" });
    await act(async () => {
      fireEvent.change(searchInput, { target: { value: "185" } });
    });
    const matched = within(screen.getByRole("list", { name: "项目" })).getAllByRole("heading");
    expect(matched).toHaveLength(1);
    expect(matched[0]).toHaveTextContent("短剧 185");

    // 清空搜索后恢复渐进窗口，不一次性渲染 199 张
    await act(async () => {
      fireEvent.change(searchInput, { target: { value: "" } });
    });
    expect(within(screen.getByRole("list", { name: "项目" })).getAllByRole("listitem")).toHaveLength(24);
  });

  it("重排和触发单项操作时不重渲未受影响的卡片", async () => {
    const gridTimestamp = "2026-01-02T00:00:00Z";
    const projects = Array.from({ length: 20 }, (_, i) => {
      const idx = String(i + 1).padStart(2, "0");
      return {
        ...summary(`proj-${idx}`, `短剧 ${idx}`, [1]),
        last_activity_at: i === 0 ? "2026-01-01T00:00:00Z" : gridTimestamp,
      };
    });
    vi.spyOn(API, "listProjects").mockResolvedValue({ projects });
    const isJustNowSpy = vi.spyOn(dateFormat, "isJustNow");

    const user = userEvent.setup();
    await openLobby();

    // 切换排序（仅重排已挂载的 19 张网格卡）：React.memo 跳过全部未变动网格卡
    isJustNowSpy.mockClear();
    await user.click(screen.getByRole("combobox", { name: "项目排序" }));
    await user.click(await screen.findByRole("option", { name: "最早活动" }));
    expect(within(screen.getByRole("list", { name: "项目" })).getAllByRole("heading")[0]).toHaveTextContent("短剧 20");
    expect(isJustNowSpy.mock.calls.filter(([ts]) => ts === gridTimestamp)).toHaveLength(0);

    // 单击打开单卡操作菜单并弹出重命名弹窗：其余网格卡不重渲
    await user.click(screen.getByRole("button", { name: "「短剧 20」的更多操作" }));
    await user.click(await screen.findByRole("menuitem", { name: "重命名" }));
    expect(await screen.findByLabelText("项目标题")).toHaveValue("短剧 20");
    expect(isJustNowSpy.mock.calls.filter(([ts]) => ts === gridTimestamp)).toHaveLength(0);
  });

  it("惰性 DropdownMenu 支持单击、Enter、Space、ArrowDown 打开，Escape 关闭后归还焦点", async () => {
    vi.spyOn(API, "listProjects").mockResolvedValue({
      projects: [summary("p1", "甲稿", [1]), summary("p2", "乙稿", [1]), summary("p3", "丙稿", [1])],
    });
    const user = userEvent.setup();
    await openLobby();

    expect(document.querySelectorAll('[data-slot="dropdown-menu-trigger"], [aria-haspopup="menu"]')).toHaveLength(0);

    // 1. 键盘 Enter 打开未挂载菜单 -> Escape 关闭 -> 焦点回到触发按钮
    const btn1 = screen.getByRole("button", { name: "「甲稿」的更多操作" });
    btn1.focus();
    await user.keyboard("{Enter}");
    expect(await screen.findByRole("menuitem", { name: "重命名" })).toBeVisible();
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("menuitem", { name: "重命名" })).not.toBeInTheDocument());
    expect(screen.getByRole("button", { name: "「甲稿」的更多操作" })).toHaveFocus();

    // 2. 键盘 Space 打开未挂载菜单 -> Escape 关闭 -> 焦点回到触发按钮
    const btn2 = screen.getByRole("button", { name: "「乙稿」的更多操作" });
    btn2.focus();
    await user.keyboard(" ");
    expect(await screen.findByRole("menuitem", { name: "删除" })).toBeVisible();
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("menuitem", { name: "删除" })).not.toBeInTheDocument());
    expect(screen.getByRole("button", { name: "「乙稿」的更多操作" })).toHaveFocus();

    // 3. 键盘 ArrowDown 打开未挂载菜单 -> Escape 关闭 -> 焦点回到触发按钮
    const btn3 = screen.getByRole("button", { name: "「丙稿」的更多操作" });
    btn3.focus();
    await user.keyboard("{ArrowDown}");
    expect(await screen.findByRole("menuitem", { name: "导出" })).toBeVisible();
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("menuitem", { name: "导出" })).not.toBeInTheDocument());
    expect(screen.getByRole("button", { name: "「丙稿」的更多操作" })).toHaveFocus();
  });
});
