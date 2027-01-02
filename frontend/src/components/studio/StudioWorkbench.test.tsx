import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { Router } from "wouter";
import { memoryLocation } from "wouter/memory-location";
import { materialsApi } from "@/api/materials";
import { API } from "@/api";
import { episodesApi } from "@/api/episodes";
import { projectsApi } from "@/api/projects";
import { LeaveGuardProvider, useLeaveGuard } from "@/components/shared/edit-unit/LeaveGuard";
import { useAppStore } from "@/stores/app-store";
import { useAssistantStore } from "@/stores/assistant-store";
import { useAuthStore } from "@/stores/auth-store";
import { useConfigStatusStore } from "@/stores/config-status-store";
import { markFreshProject } from "@/onboarding/fresh-project";
import { useProjectsStore } from "@/stores/projects-store";
import { defaultTaskStats } from "@/stores/tasks-store";
import { createDeferred } from "@/test/deferred";
import { makeNarrationSegment, makeTask, makeWorkspaceResponse } from "@/test/factories";
import { FakeSseStream } from "@/test/fakeSseStream";
import { stubMediaElementPlayback } from "@/test/media-element";
import { seedTaskState } from "@/test/task-state";
import { lazyNamed } from "@/utils/lazy-component";
import * as stageChunks from "./studio-stage-chunks";
import { useStudioStore } from "./studio-store";
import { StudioWorkbench } from "./StudioWorkbench";

beforeEach(() => {
  vi.spyOn(document.documentElement, "clientWidth", "get").mockReturnValue(1024);
  useStudioStore.setState(useStudioStore.getInitialState(), true);
  useAppStore.setState(useAppStore.getInitialState(), true);
  vi.spyOn(projectsApi, "getPendingItems").mockResolvedValue({ pending_items: [] });
  vi.spyOn(API, "listAssistantSkills").mockResolvedValue({ skills: [] });
  vi.spyOn(API, "openProjectEventStream").mockImplementation(() => new FakeSseStream());
  vi.spyOn(API, "listAssistantSessions").mockResolvedValue({ sessions: [] });
  vi.spyOn(API, "getWorkspace").mockResolvedValue(makeWorkspaceResponse({
    title: "故事", content_mode: "narration", style: "", characters: {}, episodes: [],
  }));
  vi.spyOn(API, "listTasks").mockResolvedValue({ items: [], total: 0, page: 1, page_size: 200 });
  vi.spyOn(API, "getActiveTasks").mockResolvedValue({ items: [], truncated: false });
  vi.spyOn(API, "getTaskStats").mockResolvedValue({ stats: defaultTaskStats });
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  FakeSseStream.reset();
});

async function openWorkbench(path: string, guarded = false) {
  const router = memoryLocation({ path: `/app/studio/${path}`, record: true });
  await act(async () => {
    render(<Router hook={router.hook} searchHook={router.searchHook}>
      {guarded ? <LeaveGuardProvider><StudioWorkbench /></LeaveGuardProvider> : <StudioWorkbench />}
    </Router>);
  });
  return router;
}

it("导入原文解释改编方式，按字符计数并保护未提交的稿件", async () => {
  vi.spyOn(CSS, "supports").mockReturnValue(false);
  vi.spyOn(episodesApi, "getWholeSource").mockResolvedValue(null);
  await openWorkbench("live/source");
  const draft = await screen.findByRole("textbox", { name: "导入" });
  const stage = within(screen.getByTestId("studio-stage"));
  const start = stage.getByRole("button", { name: "直接新建第 1 集" });
  expect(stage.getByRole("heading", { name: "导入小说或剧本" })).toBeVisible();
  expect(stage.getByRole("list", { name: "创作流程" })).toHaveTextContent("导入分集脚本分镜剪辑");
  expect(stage.getByRole("heading", { name: "从第 1 集开始" })).toBeVisible();
  expect(stage.getByRole("button", { name: "手动填写" })).toBeVisible();
  expect(stage.queryByRole("button", { name: "编辑" })).not.toBeInTheDocument();
  expect(stage.queryByText(/价格未知/)).not.toBeInTheDocument();
  expect(start).toBeEnabled();
  expect(stage.getByText(/由 AI 改编为脚本/)).toBeVisible();
  fireEvent.click(stage.getByRole("button", { name: "剧本" }));
  expect(stage.getByText(/台词与画外音逐字保留/)).toBeVisible();
  const pick = stage.getByRole("button", { name: "选择文件" });
  const submit = stage.getByRole("button", { name: "导入" });
  fireEvent.change(draft, { target: { value: "🌧雨落。" } });
  expect(stage.getByText("4 字")).toBeVisible();
  fireEvent.click(stage.getByRole("button", { name: "展开输入框" }));
  fireEvent.click(stage.getByRole("button", { name: "收起输入框" }));
  expect(draft).not.toHaveAttribute("style", expect.stringContaining("height:"));
  expect(draft).toHaveValue("🌧雨落。");
  expect(pick).toBeDisabled();
  expect(submit).toBeEnabled();
  fireEvent.click(stage.getByRole("button", { name: "清空" }));
  expect(draft).toHaveValue("");
  expect(pick).toBeEnabled();
  expect(submit).toBeDisabled();
});

async function openSourceDraft() {
  vi.spyOn(document.documentElement, "clientWidth", "get").mockReturnValue(1600);
  vi.spyOn(episodesApi, "getWholeSource").mockResolvedValue(null);
  mockEpisodes().mockResolvedValue(null);
  const router = await openWorkbench("live/source", true);
  const draft = await screen.findByRole("textbox", { name: "导入" });
  fireEvent.change(draft, { target: { value: "未提交的原文" } });
  return { router, draft };
}

it("Agent 加载失败且取消刷新时，面板内显示错误并保留未提交的原文", async () => {
  const { draft } = await openSourceDraft();
  const reload = vi.fn(() => window.dispatchEvent(new Event("beforeunload", { cancelable: true })));
  const FailedAgent = lazyNamed(() => Promise.reject(new Error("chunk 404")), "AgentPanelContent", {
    reload, reloadBlockedAfterMs: 0,
  });
  vi.spyOn(stageChunks, "AgentPanelContent").mockImplementation(() => <FailedAgent />);
  vi.spyOn(console, "error").mockImplementation(() => {});

  fireEvent.click(screen.getByTestId("studio-session-new"));

  const panel = within(screen.getByTestId("studio-agent"));
  expect(await panel.findByRole("alert")).toHaveTextContent("页面加载失败");
  expect(reload).toHaveReturnedWith(false);
  expect(draft).toBeInTheDocument();
  expect(draft).toHaveValue("未提交的原文");
});

it("新建一集失败时仍保留原文草稿", async () => {
  const create = vi.spyOn(episodesApi, "createEpisode").mockRejectedValue(new Error("offline"));
  const { draft } = await openSourceDraft();
  fireEvent.click(screen.getByRole("button", { name: "新建一集" }));
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "放弃修改" })); });
  expect(create).toHaveBeenCalledOnce();
  expect(draft).toHaveValue("未提交的原文");
});

it("预览删除影响和确认删除失败时都保留原文，实际删除后才放弃", async () => {
  const remove = vi.spyOn(episodesApi, "deleteEpisode")
    .mockResolvedValueOnce({ status: "confirmation_required", impact: { revision: "v1", text: "删除影响" } })
    .mockRejectedValueOnce(new Error("offline"))
    .mockResolvedValueOnce({ status: "deleted", impact: { revision: "v1" } });
  const { draft } = await openSourceDraft();
  vi.spyOn(useProjectsStore.getState(), "refreshProject").mockResolvedValue("success");
  fireEvent.click(within(screen.getByTestId("studio-sidebar")).getByRole("button", { name: "「开篇」的操作" }));
  fireEvent.click(await screen.findByRole("menuitem", { name: "删除" }));
  const dialog = await screen.findByRole("dialog", { name: "删除「开篇」" });
  expect(dialog).toHaveTextContent("删除影响");
  expect(draft).toHaveValue("未提交的原文");
  const confirm = async () => {
    fireEvent.click(within(dialog).getByRole("button", { name: "删除" }));
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: "放弃修改" })); });
    expect(remove).toHaveBeenLastCalledWith("live", 1, "v1");
  };
  await confirm();
  expect(dialog).toHaveTextContent("offline");
  expect(draft).toHaveValue("未提交的原文");
  await confirm();
  expect(draft).toHaveValue("");
});

it("取消待处理跳转后还在原文页，下一步入口不变", async () => {
  vi.mocked(projectsApi.getPendingItems).mockResolvedValue({ pending_items: [
    { stage: "script", target: { kind: "episode", episode_id: 2 }, reason: "empty_script", action: "add_shot", shot_number: null },
  ] });
  const { router, draft } = await openSourceDraft();
  fireEvent.click(screen.getByTestId("studio-next-step"));
  const panel = await screen.findByRole("dialog", { name: "待处理清单" });
  fireEvent.click(within(panel).getByRole("button", { name: /第 2 集/ }));
  fireEvent.click(await screen.findByRole("button", { name: "继续编辑" }));
  expect(router.history.at(-1)).toMatch(/live\/source$/);
  expect(draft).toHaveValue("未提交的原文");
  expect(screen.getByTestId("studio-next-step")).toBeInTheDocument();
});

it("灵感项目在写入原文前实时显示故事稿，工具和思考内容不进入稿件", async () => {
  vi.mocked(API.getWorkspace).mockResolvedValue(makeWorkspaceResponse({
    title: "信箱", from_idea: true, content_mode: "drama", style: "", characters: {},
    episodes: [{ episode: 1, title: "开篇", script_file: "", script_status: "none" }],
  }));
  await openWorkbench("live/episodes/1/script");
  const story = await screen.findByRole("log", { name: "故事稿" });
  const agent = useAssistantStore.getState();
  act(() => agent.setDraftSnapshot({
    message_id: "draft", content: [
      { type: "thinking", thinking: "构思反转" },
      { type: "tool_use", name: "Read", input: { file: "notes.md" } },
      { type: "text", text: "她收到" },
    ],
  }, 1));
  expect(story).toHaveTextContent(/^她收到$/);
  act(() => agent.applyDeltas([{ message_id: "draft", block_index: 2, rev: 2, delta_type: "text_delta", text: "一封信。" }]));
  expect(story).toHaveTextContent(/^她收到一封信。$/);
});

it("只通知当前项目新增的失败", async () => {
  await openWorkbench("live");
  const task = makeTask({ project_name: "live", task_type: "character", resource_id: "Alice", status: "failed" });
  act(() => seedTaskState({ connected: true, tasks: [task, { ...task, task_id: "t2", project_name: "other" }] }));
  expect(screen.getByRole("button", { name: /工作区通知/ })).toHaveAccessibleName("工作区通知，未读 1 条");
  expect(useAppStore.getState().workspaceNotifications[0]?.target).toMatchObject({ kind: "asset", asset_id: "Alice" });

});

it.each([false, true])("关闭 Agent 后焦点回原会话，已折叠时回组按钮（折叠 %s）", async (collapsed) => {
  vi.spyOn(document.documentElement, "clientWidth", "get").mockReturnValue(1600);
  vi.mocked(API.listAssistantSessions).mockResolvedValue({
    sessions: [{ id: "s1", project_name: "live", title: "拟稿", status: "idle", created_at: "", updated_at: "" }],
  });
  await openWorkbench("live");
  const group = screen.getByRole("button", { name: "Agent 会话" });
  const row = screen.getByRole("button", { name: "拟稿 · 空闲" });
  fireEvent.click(row);
  if (collapsed) fireEvent.click(group);
  const close = await screen.findByRole("button", { name: "关闭 Agent 面板" });
  close.focus();
  fireEvent.click(close);
  expect(collapsed ? group : row).toHaveFocus();
});

it("窄侧栏没有会话时仅保留一个新会话入口，关闭面板后焦点回到该入口", async () => {
  useStudioStore.setState({ sidebarPreference: "rail" });
  await openWorkbench("live");
  const sessions = within(screen.getByTestId("studio-sessions"));
  const create = sessions.getByRole("button", { name: "新会话" });
  expect(sessions.getAllByRole("button")).toHaveLength(1);
  fireEvent.click(create);
  const close = await screen.findByRole("button", { name: "关闭 Agent 面板" });
  close.focus();
  fireEvent.click(close);
  expect(create).toHaveFocus();
});

it("斜杠连续开合时只保留当前形变，收起时焦点立即回到新会话", async () => {
  vi.spyOn(document.documentElement, "clientWidth", "get").mockReturnValue(1280);
  await openWorkbench("live/episodes/1/shots");
  vi.useFakeTimers();
  // jsdom 没有布局。为面板及其锚点提供可见尺寸，让真实的动画走完。
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
    if (this.dataset.testid === "studio-sidebar") {
      return new DOMRect(8, 8, this.parentElement?.dataset.sidebar === "rail" ? 56 : 240, 884);
    }
    return this.dataset.testid === "studio-agent" ? new DOMRect(72, 8, 380, 884) : new DOMRect(18, 400, 36, 36);
  });
  const toggle = () => fireEvent.keyDown(window, { key: "/" });
  const lenses = () => document.querySelectorAll("[data-agent-morph-lens]");
  toggle();
  expect(lenses()).toHaveLength(1);
  act(() => {
    vi.advanceTimersByTime(120);
  });
  expect(screen.getByTestId("studio-shell")).toHaveAttribute("data-sidebar", "rail");
  toggle();
  expect(screen.getByTestId("studio-session-new")).toHaveFocus();
  expect(screen.queryByTestId("studio-agent")).not.toBeInTheDocument();
  expect(lenses()).toHaveLength(1);
  act(() => {
    vi.advanceTimersByTime(90);
  });
  const inner = screen.getByTestId("studio-sidebar").querySelector("[data-sidebar-inner]");
  expect(inner).toHaveStyle({ opacity: "0" });
  toggle();
  expect(inner).not.toHaveStyle({ opacity: "0" });
  act(() => {
    vi.advanceTimersByTime(400);
  });
  expect(screen.getByTestId("studio-agent")).toBeVisible();
  expect(lenses()).toHaveLength(0);
  expect(document.querySelector("aside[inert]")).toBeNull();
  expect(screen.getByTestId("studio-shell")).not.toHaveAttribute("data-agent-morphing");
  toggle();
  fireEvent.resize(window);
  expect(lenses()).toHaveLength(0);
  expect(document.querySelector("aside[inert]")).toBeNull();
});

it("减弱动态时立即开合面板，不挂载形变层", async () => {
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: query.includes("prefers-reduced-motion"), addEventListener: vi.fn(), removeEventListener: vi.fn(),
  }));
  await openWorkbench("live/assets");
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue(new DOMRect(18, 400, 36, 36));
  fireEvent.click(screen.getByTestId("studio-session-new"));
  expect(screen.getByLabelText("Agent 面板")).toBeVisible();
  expect(document.querySelector("[data-agent-morph-lens]")).toBeNull();
  fireEvent.keyDown(window, { key: "/" });
  expect(screen.getByTestId("studio-session-new")).toHaveFocus();
  expect(screen.queryByLabelText("Agent 面板")).not.toBeInTheDocument();
});

it("宽侧栏折叠会话后，窄侧栏仍能直接打开运行中的会话或新建会话", async () => {
  useStudioStore.setState({ sidebarPreference: "rail", sessionsCollapsed: true });
  vi.mocked(API.listAssistantSessions).mockResolvedValue({
    sessions: [{ id: "s1", project_name: "live", title: "拟稿", status: "running", created_at: "", updated_at: "" }],
  });
  await openWorkbench("live");
  const sessions = within(screen.getByTestId("studio-sessions"));
  const session = sessions.getByRole("button", { name: "拟稿 · 运行中" });
  expect(session).toHaveAttribute("title", "拟稿 · 运行中");
  expect(sessions.getAllByRole("button")).toHaveLength(2);
  fireEvent.click(session);
  expect(session).toHaveAttribute("aria-current", "true");
  fireEvent.click(sessions.getByRole("button", { name: "新会话" }));
  expect(session).not.toHaveAttribute("aria-current");
});

function mockEpisodes(secondId = 2) {
  vi.mocked(API.getWorkspace).mockResolvedValue(makeWorkspaceResponse({
    title: "故事", content_mode: "narration", style: "", characters: {},
    episodes: [
      { episode: 1, title: "第1集 · 开篇", script_file: "scripts/custom.json", script_status: "generated" },
      { episode: secondId, title: "Episode 2 – 后续", script_file: "", script_status: "none" },
    ],
  }));
  return vi.spyOn(API, "getScript");
}

it("手机底栏切换阶段，素材库和检查器依次在单列舞台上打开", async () => {
  vi.spyOn(document.documentElement, "clientWidth", "get").mockReturnValue(375);
  mockEpisodes().mockResolvedValue(null);
  vi.spyOn(API, "listEditTimelines").mockResolvedValue({ timelines: [] });
  const router = await openWorkbench("live/episodes/1/script");
  const bar = within(screen.getByTestId("studio-topbar"));
  expect(bar.getByRole("button", { name: "编辑分集标题" })).toHaveTextContent("开篇");
  expect(bar.queryByRole("navigation")).not.toBeInTheDocument();
  const dock = within(screen.getByTestId("mobile-studio-dock"));
  expect(dock.getByRole("button", { name: "脚本" })).toHaveAttribute("aria-current", "page");
  expect(dock.queryByTestId("mobile-bin-trigger")).not.toBeInTheDocument();
  fireEvent.click(dock.getByRole("button", { name: "剪辑" }));
  expect(router.history.at(-1)).toMatch(/episodes\/1\/edit$/);
  fireEvent.click(dock.getByTestId("mobile-bin-trigger"));
  const bin = await screen.findByRole("dialog", { name: "素材库" });
  fireEvent.click(within(bin).getByRole("button", { name: "关闭" }));
  fireEvent.click(dock.getByTestId("mobile-inspector-trigger"));
  expect(await screen.findByRole("dialog", { name: "检查器" })).toBeVisible();
  expect(screen.getAllByRole("dialog")).toHaveLength(1);
});

it("手机侧栏选集或切项目页后收起，底栏能回到最近一集", async () => {
  vi.spyOn(document.documentElement, "clientWidth", "get").mockReturnValue(390);
  mockEpisodes().mockResolvedValue(null);
  const router = await openWorkbench("live/episodes/1/script");
  const menu = screen.getByTestId("mobile-sidebar-trigger");
  fireEvent.click(menu);
  const sidebar = await screen.findByRole("dialog", { name: "项目侧栏" });
  fireEvent.click(within(sidebar).getByRole("button", { name: /^第 2 集/ }));
  expect(router.history.at(-1)).toMatch(/episodes\/2\/script$/);
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  fireEvent.click(menu);
  fireEvent.click(within(await screen.findByTestId("studio-sidebar-sheet")).getByRole("button", { name: "项目资产" }));
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  const dock = within(screen.getByTestId("mobile-studio-dock"));
  fireEvent.click(dock.getByRole("button", { name: /后续/ }));
  expect(router.history.at(-1)).toMatch(/episodes\/2\/script$/);
});

it("手机会话和检查器互斥，重新打开 Agent 回到原会话", async () => {
  vi.spyOn(document.documentElement, "clientWidth", "get").mockReturnValue(390);
  mockEpisodes().mockResolvedValue(null);
  const session = { id: "s1", project_name: "live", title: "拟稿", status: "running" as const, created_at: "", updated_at: "" };
  vi.mocked(API.listAssistantSessions).mockResolvedValue({ sessions: [session] });
  vi.spyOn(API, "getAssistantSession").mockResolvedValue({ session });
  const router = await openWorkbench("live/episodes/1/script");
  fireEvent.click(screen.getByTestId("mobile-sidebar-trigger"));
  fireEvent.click(await screen.findByRole("button", { name: "拟稿 · 运行中" }));
  expect(await screen.findByRole("dialog", { name: "Agent 面板" })).toBeVisible();
  expect(screen.getAllByRole("dialog")).toHaveLength(1);
  expect(document.querySelector("[data-agent-morph-lens]")).toBeNull();
  act(() => useStudioStore.getState().setInspectorDrawerOpen(true));
  expect(router.history.at(-1)).toMatch(/episodes\/1\/script$/);
  expect(await screen.findByRole("dialog", { name: "检查器" })).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "关闭检查器" }));
  fireEvent.click(screen.getByTestId("mobile-agent-trigger"));
  expect(router.history.at(-1)).toContain("session=s1");
  expect(screen.getAllByRole("dialog")).toHaveLength(1);
  act(() => useStudioStore.getState().setMobileOverlay("sidebar"));
  expect(router.history.at(-1)).toMatch(/episodes\/1\/script$/);
  expect(await screen.findByRole("dialog", { name: "项目侧栏" })).toBeVisible();
  fireEvent.keyDown(window, { key: "/" });
  expect(await screen.findByRole("dialog", { name: "Agent 面板" })).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "关闭 Agent 面板" }));
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
});

it("768 像素保留桌面侧栏和顶栏阶段导航", async () => {
  vi.spyOn(document.documentElement, "clientWidth", "get").mockReturnValue(768);
  mockEpisodes().mockResolvedValue(null);
  await openWorkbench("live/episodes/1/script");
  expect(screen.getByTestId("studio-sidebar")).toBeVisible();
  expect(within(screen.getByTestId("studio-topbar")).getByRole("navigation", { name: "阶段" })).toBeVisible();
  expect(screen.queryByTestId("mobile-studio-dock")).not.toBeInTheDocument();
});

it("脚本和分镜阶段都能看到本集加载失败，重试读取绑定文件后显示镜头", async () => {
  const getScript = mockEpisodes().mockRejectedValue(new Error("503"));
  await openWorkbench("live/episodes/1/script");
  expect(screen.getByTestId("studio-stage")).toHaveTextContent("本集脚本加载失败");
  fireEvent.click(screen.getByRole("button", { name: "分镜" }));
  const stage = screen.getByTestId("studio-stage");
  expect(stage).toHaveTextContent("本集脚本加载失败");

  getScript.mockResolvedValue({
    script: {
      episode: 1, title: "开篇", content_mode: "narration", novel: { title: "故事", chapter: "1" },
      segments: [makeNarrationSegment()],
    },
    revision: 1,
  });
  fireEvent.click(screen.getByRole("button", { name: "重试" }));
  expect(stage).toHaveTextContent("正在加载本集脚本");
  expect(await screen.findByRole("button", { name: /^E1S01/ })).toBeInTheDocument();
  expect(getScript).toHaveBeenLastCalledWith("live", "custom.json", expect.anything());
  fireEvent.click(screen.getByRole("button", { name: /^第 2 集/ }));
  expect(stage).toHaveTextContent("本集还没有脚本");
});

it("从项目页返回已加载的分集时同步显示可编辑的脚本", async () => {
  const snapshot = (revision: number) => ({
    script: {
      episode: 1, title: "开篇", content_mode: "narration" as const, novel: { title: "故事", chapter: "1" },
      segments: [makeNarrationSegment({ novel_text: "旁白" + revision })],
    },
    revision,
  });
  const get = mockEpisodes().mockResolvedValue(snapshot(1));
  await openWorkbench("live/episodes/1/script");
  const sidebar = within(screen.getByTestId("studio-sidebar"));
  let revision = 1;
  for (const name of ["原文与分集", "项目资产"]) {
    const next = createDeferred<ReturnType<typeof snapshot>>();
    get.mockReturnValueOnce(next.promise);
    fireEvent.click(sidebar.getByRole("button", { name }));
    fireEvent.click(sidebar.getByRole("button", { name: /^第 1 集/ }));
    const card = within(screen.getByRole("article", { name: "E1S01" }));
    expect(card.getByRole("spinbutton")).toBeEnabled();
    expect(card.getByDisplayValue("旁白" + revision)).toBeVisible();
    await act(async () => next.resolve(snapshot(++revision)));
    expect(screen.getByDisplayValue("旁白" + revision)).toBeVisible();
  }
});

it("从全集定位到单镜视频，放大后仍查看该视频并暂停底层播放", async () => {
  const { pause } = stubMediaElementPlayback();
  vi.spyOn(API, "getVersions").mockResolvedValue({ resource_type: "videos", resource_id: "E1S01", current_version: 0, versions: [] });
  mockEpisodes().mockResolvedValue({
    script: {
      episode: 1, title: "开篇", content_mode: "narration", novel: { title: "故事", chapter: "1" },
      segments: [makeNarrationSegment({ generated_assets: {
        storyboard_image: "storyboards/a.png", video_clip: "videos/a.mp4", status: "completed",
        storyboard_last_image: null, video_thumbnail: null, video_uri: null, grid_id: null, grid_cell_index: null,
      } })],
    },
    revision: 1,
  });
  const router = await openWorkbench("live/episodes/1/shots");
  const stage = screen.getByTestId("studio-stage");
  fireEvent.click(within(stage).getByRole("button", { name: "全集" }));
  await act(async () => router.navigate("/app/studio/live/episodes/1/shots?shot=E1S01&preview=video&t=2.25"));
  const video = stage.querySelector("video")!;
  fireEvent.loadedMetadata(video);
  expect(video.currentTime).toBe(2.25);
  expect.soft(video.closest("[inert]")).toBeNull();
  pause.mockClear();
  fireEvent.click(within(stage).getByRole("button", { name: "放大查看" }));
  const dialog = await screen.findByRole("dialog");
  expect.soft(dialog.querySelector("video")).toHaveAttribute("src", expect.stringContaining("/videos/a.mp4"));
  expect(pause.mock.contexts).toContain(video);
  cleanup();
});

it("顶栏按键切阶段，脚本页改名只保存一次，取消编辑保留旧标题", async () => {
  mockEpisodes().mockResolvedValue(null);
  const rename = vi.spyOn(episodesApi, "updateEpisodeTitle").mockResolvedValue({ success: true, episode: { episode: 1, title: "初雪" } });
  const router = await openWorkbench("live/episodes/1/script");
  const refresh = vi.spyOn(useProjectsStore.getState(), "refreshProject").mockResolvedValue("success");
  const bar = within(screen.getByTestId("studio-topbar"));
  expect(bar.getByRole("heading")).toHaveTextContent(/^第 1 集 · 开篇$/);
  expect(screen.getByRole("button", { name: "第 2 集 · 后续" })).toBeInTheDocument();
  const edit = () => {
    fireEvent.click(bar.getByRole("button", { name: "编辑分集标题" }));
    const input = bar.getByRole("textbox");
    fireEvent.change(input, { target: { value: " 初雪 " } });
    return input;
  };
  fireEvent.keyDown(edit(), { key: "Escape" });
  expect(rename).not.toHaveBeenCalled();
  const input = edit();
  await act(async () => { fireEvent.keyDown(input, { key: "Enter" }); });
  expect(rename).toHaveBeenCalledExactlyOnceWith("live", 1, "初雪");
  expect(refresh).toHaveBeenCalledWith("live", { scope: { episodes: [1] } });
  await act(async () => { await new Promise((resolve) => requestAnimationFrame(resolve)); });
  expect(bar.getByRole("button", { name: "编辑分集标题" })).toHaveFocus();
  const script = bar.getByRole("button", { name: "脚本" });
  expect(script).toHaveAttribute("aria-current", "page");
  fireEvent.keyDown(script, { key: "ArrowRight" });
  expect(router.history.at(-1)).toMatch(/episodes\/1\/shots$/);
  expect(bar.getByRole("button", { name: "分镜" })).toHaveAttribute("aria-current", "page");
  expect(bar.queryByRole("button", { name: "编辑分集标题" })).not.toBeInTheDocument();
});

it("待处理项与下一步合并为单一入口，选中后跳转并提供返回入口，收起的侧栏用提示显示会话全名", async () => {
  useStudioStore.setState({ sidebarPreference: "rail" });
  mockEpisodes(3).mockResolvedValue(null);
  vi.mocked(API.listAssistantSessions).mockResolvedValue({
    sessions: [{ id: "s1", project_name: "live", title: "修正夜景灯光", status: "idle", created_at: "", updated_at: "" }],
  });
  vi.mocked(projectsApi.getPendingItems).mockResolvedValue({ pending_items: [
    { stage: "script", target: { kind: "episode", episode_id: 3 }, reason: "missing_script", action: "patch_episode_script", shot_number: null },
  ] });
  const router = await openWorkbench("live/episodes/1/script");
  const session = screen.getByRole("button", { name: /修正夜景灯光/ });
  expect(session).toHaveAttribute("title", "修正夜景灯光 · 空闲");
  expect(session).not.toHaveTextContent("修正夜景");
  fireEvent.click(screen.getByTestId("studio-next-step"));
  const panel = await screen.findByRole("dialog", { name: "待处理清单" });
  fireEvent.click(within(panel).getByRole("button", { name: /第 2 集/ }));
  expect(router.history.at(-1)).toMatch(/episodes\/3\/script$/);
  expect(screen.getByTestId("studio-return")).toHaveTextContent("返回原处");
  fireEvent.click(screen.getByRole("button", { name: "不再返回" }));
  expect(screen.getByTestId("studio-next-step")).toBeInTheDocument();
});

it("无待处理项时仍可打开下一步菜单", async () => {
  mockEpisodes().mockResolvedValue(null);
  await openWorkbench("live/episodes/1/script");
  fireEvent.click(screen.getByTestId("studio-next-step"));
  expect(await screen.findByRole("dialog", { name: "待处理清单" })).toHaveTextContent("暂无待处理事项");
});

it("打开下一步菜单可查看原因与操作，打开时不跳转", async () => {
  mockEpisodes().mockResolvedValue(null);
  vi.mocked(projectsApi.getPendingItems).mockResolvedValue({ pending_items: [
    { stage: "script", target: { kind: "episode", episode_id: 1 }, reason: "empty_script", action: "add_shot", shot_number: null },
  ] });
  const router = await openWorkbench("live/episodes/1/script");
  const length = router.history.length;
  fireEvent.click(screen.getByTestId("studio-next-step"));
  const panel = await screen.findByRole("dialog", { name: "待处理清单" });
  expect(panel).toHaveTextContent("本集还没有镜头");
  expect(panel).toHaveTextContent("添加镜头");
  expect(router.history).toHaveLength(length);
});

it("分镜阶段需分镜图与视频都齐才标完成，剪辑阶段只按后端 completed 标完成", async () => {
  vi.mocked(API.getWorkspace).mockResolvedValue(makeWorkspaceResponse({
    title: "故事", content_mode: "drama", generation_mode: "storyboard", style: "", characters: {},
    episodes: [
      {
        episode: 1,
        title: "图齐缺片",
        script_file: "scripts/ep1.json",
        script_status: "generated",
        status: "in_production",
        storyboards: { total: 1, available: 1 },
        videos: { total: 1, available: 0 },
      },
      {
        episode: 2,
        title: "片齐缺时间线",
        script_file: "scripts/ep2.json",
        script_status: "generated",
        status: "in_production",
        storyboards: { total: 1, available: 1 },
        videos: { total: 1, available: 1 },
      },
      {
        episode: 3, title: "片齐缺图", script_file: "", status: "in_production",
        storyboards: { total: 1, available: 0 }, videos: { total: 1, available: 1 },
      },
      {
        episode: 4, title: "已完成", script_file: "", status: "completed",
        storyboards: { total: 1, available: 1 }, videos: { total: 1, available: 1 },
      },
    ],
  }));
  vi.spyOn(API, "getScript").mockResolvedValue(null);
  await openWorkbench("live/episodes/1/script");
  const bar = within(screen.getByTestId("studio-topbar"));
  expect(bar.getByRole("button", { name: /分镜/ })).toHaveTextContent("2");
  expect(bar.getByRole("button", { name: /剪辑/ })).toHaveTextContent("3");
  fireEvent.click(screen.getByRole("button", { name: /^第 2 集/ }));
  expect(bar.getByRole("button", { name: "分镜" }).querySelector("svg")).toBeInTheDocument();
  expect(bar.getByRole("button", { name: "剪辑" })).toHaveTextContent("3");
  fireEvent.click(screen.getByRole("button", { name: /^第 3 集/ }));
  expect(bar.getByRole("button", { name: "分镜" })).toHaveTextContent("2");
  fireEvent.click(screen.getByRole("button", { name: /^第 4 集/ }));
  expect(bar.getByRole("button", { name: "剪辑" }).querySelector("svg")).toBeInTheDocument();
});

it("侧栏退出登录前确认未保存编辑，取消时保持登录", async () => {
  const logout = vi.fn();
  useAuthStore.setState({ token: "tok", username: "alice", logout });
  function DirtyProbe() {
    useLeaveGuard({ dirty: true, save: null });
    return null;
  }
  const router = memoryLocation({ path: "/app/studio/live", record: true });
  await act(async () => {
    render(
      <Router hook={router.hook}>
        <LeaveGuardProvider>
          <DirtyProbe />
          <StudioWorkbench />
        </LeaveGuardProvider>
      </Router>,
    );
  });
  fireEvent.click(screen.getByTestId("studio-account"));
  fireEvent.click(await screen.findByRole("button", { name: "登出" }));
  expect(logout).not.toHaveBeenCalled();
  const dialog = await screen.findByRole("alertdialog");
  fireEvent.click(within(dialog).getByRole("button", { name: "继续编辑" }));
  expect(logout).not.toHaveBeenCalled();
  fireEvent.click(screen.getByTestId("studio-account"));
  fireEvent.click(await screen.findByRole("button", { name: "登出" }));
  const confirm = await screen.findByRole("alertdialog");
  fireEvent.click(within(confirm).getByRole("button", { name: "放弃修改" }));
  expect(logout).toHaveBeenCalledOnce();
  useAuthStore.setState(useAuthStore.getInitialState(), true);
});

it("广告项目只显示项目资产，能从资产页回到单集脚本", async () => {
  vi.mocked(API.getWorkspace).mockResolvedValue(makeWorkspaceResponse({
    title: "广告", content_mode: "ad", style: "", characters: {},
    episodes: [{ episode: 1, title: "夏天", script_file: "", script_status: "none" }],
  }));
  const router = await openWorkbench("live/assets");
  const sidebar = within(screen.getByTestId("studio-sidebar"));
  expect(sidebar.queryByRole("button", { name: "原文与分集" })).not.toBeInTheDocument();
  expect(sidebar.queryByRole("button", { name: "新建一集" })).not.toBeInTheDocument();
  expect(sidebar.getByRole("button", { name: "项目资产" })).toHaveAttribute("aria-current", "page");
  fireEvent.click(sidebar.getByRole("button", { name: "返回工作台" }));
  expect(router.history.at(-1)).toBe("/app/studio/live/episodes/1/script");
});

it.each([390, 1000])("%i 像素资产深链打开检查器，手动关闭后保持关闭，复用已有设定图时显示就绪", async width => {
  vi.spyOn(document.documentElement, "clientWidth", "get").mockReturnValue(width);
  vi.mocked(API.getWorkspace).mockResolvedValue(makeWorkspaceResponse({
    title: "故事", content_mode: "narration", style: "", episodes: [],
    characters: { Alice: { description: "主角", character_sheet: "characters/Alice.png" } },
  }));
  vi.spyOn(API, "getVersions").mockResolvedValue({ resource_type: "characters", resource_id: "Alice", versions: [], current_version: 0 });
  vi.spyOn(API, "getAssetSheetStatus").mockResolvedValue({ assets: [] });
  vi.spyOn(API, "estimateGeneration").mockResolvedValue({
    targets: [], skipped: [{ unit_id: "character/Alice", reason: "reuse" }], estimated_cost: null, unpriced_count: 0,
  });
  await openWorkbench("live/assets?asset=character:Alice");
  const role = width === 390 ? "dialog" : "complementary";
  const panel = await screen.findByRole(role, { name: "检查器" });
  fireEvent.change(within(panel).getByRole("textbox", { name: "描述" }), { target: { value: "未保存的描述" } });
  fireEvent.keyDown(panel, { key: "Escape" });
  expect(screen.queryByRole(role, { name: "检查器" })).not.toBeInTheDocument();
  expect(await screen.findByText("已全部就绪")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "打开检查器" }));
  expect(await screen.findByRole("textbox", { name: "描述" })).toHaveValue("未保存的描述");
});

it("从三阶段进入项目素材库，返回时恢复选中的镜头", async ({ onTestFinished }) => {
  const scrollTo = HTMLElement.prototype.scrollTo;
  HTMLElement.prototype.scrollTo = vi.fn();
  onTestFinished(() => { HTMLElement.prototype.scrollTo = scrollTo; });
  stubMediaElementPlayback();
  mockEpisodes().mockResolvedValue({
    script: {episode:1,title:"开篇",content_mode:"narration",novel:{title:"故事",chapter:"1"},segments:[makeNarrationSegment()]},
    revision:1,
  });
  const path = "live/episodes/1/shots?shot=E1S01";
  const router = await openWorkbench(path);
  const nav = within(screen.getByRole("navigation", { name: "阶段" }));
  expect(nav.getAllByRole("button")).toHaveLength(3);
  const sidebar = within(screen.getByTestId("studio-sidebar"));
  expect(sidebar.getByRole("button", {name:"项目资产"})).toBeVisible();
  expect(sidebar.getByRole("button", {name:"原文与分集"})).toBeVisible();
  fireEvent.click(sidebar.getByRole("button", {name:"素材库"}));
  expect(router.history.at(-1)).toBe("/app/studio/live/materials");
  fireEvent.click(await screen.findByRole("button", {name:"返回原处"}));
  expect(router.history.at(-1)).toBe("/app/studio/"+path);
});

it("从历史设定图带参进入项目素材库，保留失效模型并返回同一角色", async ({ onTestFinished }) => {
  const scrollTo = HTMLElement.prototype.scrollTo;
  HTMLElement.prototype.scrollTo = vi.fn();
  onTestFinished(() => { HTMLElement.prototype.scrollTo = scrollTo; });
  vi.spyOn(document.documentElement, "clientWidth", "get").mockReturnValue(1600);
  vi.mocked(API.getWorkspace).mockResolvedValue(makeWorkspaceResponse({
    title: "故事", content_mode: "narration", style: "", episodes: [],
    characters: { Alice: { description: "主角", character_sheet: "characters/Alice.png" } },
  }));
  vi.spyOn(API, "getVersions").mockResolvedValue({ resource_type: "characters", resource_id: "Alice", current_version: 2,
    versions: [1, 2].map(version => ({
      version, filename: version + ".png", file_size: 1, file_url: "/" + version, created_at: "2026-09-01", is_current: version === 2,
      prompt: "历史光线" + version, generation_params: { model: "p/retired", resolution: "2K", aspect_ratio: "9:16",
        references: [{ kind: "project_path", locator: "characters/ref.png", role: "reference_image" }] },
    })),
  });
  vi.spyOn(API, "getAssetSheetStatus").mockResolvedValue({ assets: [] });
  vi.spyOn(API, "estimateGeneration").mockResolvedValue({ targets: [], skipped: [], estimated_cost: null, unpriced_count: 0 });
  const estimate = vi.spyOn(materialsApi, "estimate").mockRejectedValue(new Error("旧模型不可用"));
  const save = vi.spyOn(API, "restoreVersion");
  const router = await openWorkbench("live/assets?asset=character:Alice");
  fireEvent.click(await screen.findByRole("button", { name: /v2.*共2版/, expanded: false }));
  fireEvent.click(await screen.findByRole("button", { name: "v1" }));
  fireEvent.click(screen.getByRole("button", { name: "带参数到素材库继续生成 · v1" }));
  expect(await screen.findByLabelText("描述想生成的画面")).toHaveValue("历史光线1");
  expect(router.history.at(-1)).toBe("/app/studio/live/materials");
  expect(await screen.findByText("旧模型不可用")).toBeVisible();
  expect(estimate).toHaveBeenCalledWith("live", expect.objectContaining({ model: "p/retired", resolution: "2K", aspect_ratio: "9:16",
    reference_inputs: [{ kind: "project_path", locator: "characters/ref.png", role: "reference_image" }] }));
  expect(screen.getByRole("button", { name: "开始生成" })).toBeDisabled();
  expect(save).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "返回原处" }));
  expect(decodeURIComponent(router.history.at(-1)!)).toContain("/live/assets?asset=character:Alice");
});

it("会话标题支持键盘编辑，取消和空值保留原名，保存后侧栏同步", async () => {
  const session = { id: "s1", project_name: "live", title: "拟稿", status: "idle" as const, created_at: "", updated_at: "" };
  vi.mocked(API.listAssistantSessions).mockResolvedValue({ sessions: [session] });
  vi.spyOn(API, "getAssistantSession").mockResolvedValue({ session });
  const rename = vi.spyOn(API, "updateAssistantSessionTitle").mockResolvedValue({ session_id: "s1", title: "初雪 片段" });
  await openWorkbench("live");
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "拟稿 · 空闲" })); });
  const heading = screen.getByRole("heading", { name: "拟稿" });
  expect(heading).toHaveFocus();
  expect(heading.previousElementSibling).toHaveAttribute("aria-hidden", "true");
  const edit = (value: string) => {
    fireEvent.click(screen.getByRole("button", { name: "编辑会话标题" }));
    const input = screen.getByRole("textbox", { name: "编辑会话标题" });
    expect(input).toHaveFocus();
    fireEvent.change(input, { target: { value } });
    return input;
  };
  fireEvent.keyDown(edit("取消"), { key: "Escape" });
  const empty = edit("   ");
  await act(async () => { empty.blur(); });
  expect(heading).toHaveTextContent("拟稿");
  const input = edit(" 初雪  片段 ");
  fireEvent.keyDown(input, { key: "Enter", isComposing: true });
  expect(rename).not.toHaveBeenCalled();
  await act(async () => { fireEvent.keyDown(input, { key: "Enter" }); });
  expect(rename).toHaveBeenCalledExactlyOnceWith("live", "s1", "初雪  片段");
  expect(heading).toHaveAccessibleName("初雪 片段");
  expect(screen.getByRole("button", { name: "初雪 片段 · 空闲" })).toBeVisible();
  expect(screen.getByRole("button", { name: "编辑会话标题" })).toHaveFocus();

  fireEvent.click(screen.getByRole("button", { name: "编辑会话标题" }));
  const untouched = screen.getByRole("textbox", { name: "编辑会话标题" });
  act(() => { useAssistantStore.getState().applySessionTitle("s1", "自动更新名"); });
  await act(async () => { untouched.blur(); });
  expect(rename).toHaveBeenCalledOnce();
  expect(heading).toHaveAccessibleName("自动更新名");

  rename.mockRejectedValueOnce(new Error("offline"));
  const retry = edit("保留草稿");
  const other = screen.getByRole("link", { name: "返回所有项目" });
  await act(async () => { other.focus(); retry.blur(); });
  expect(useAppStore.getState().toast).toMatchObject({ tone: "error", text: "更新会话标题失败：offline" });
  expect(screen.getByRole("textbox", { name: "编辑会话标题" })).toHaveValue("保留草稿");
  expect(other).toHaveFocus();
});

it("侧栏与标题栏区分等待、运行和上次错误，空闲时收起标题状态", async () => {
  const session = { id: "s1", project_name: "live", title: "拟稿", status: "idle" as const, created_at: "", updated_at: "" };
  vi.mocked(API.listAssistantSessions).mockResolvedValue({ sessions: [session] });
  vi.spyOn(API, "getAssistantSession").mockResolvedValue({ session });
  await openWorkbench("live");
  const row = screen.getByRole("button", { name: "拟稿 · 空闲" });
  await act(async () => { fireEvent.click(row); });
  const header = within(screen.getByRole("heading", { name: "拟稿" }).closest("header")!);
  expect(header.queryByRole("status")).not.toBeInTheDocument();
  const agent = useAssistantStore.getState();
  act(() => agent.updateSessionMeta({ ...session, activity: "running", last_outcome: "error" }));
  expect(header.getByRole("status")).toHaveTextContent("运行中");
  expect(row).toHaveAttribute("data-session-state", "running");
  act(() => {
    agent.updateSessionMeta({ ...session, activity: "waiting", attention: "approval" });
    agent.upsertPendingApproval({ session_id: "s1", approval_id: "ask", category: "generate", tool_name: "generate" });
  });
  expect(header.getByRole("status")).toHaveTextContent("等你确认");
  expect(row).toHaveAttribute("data-session-state", "attention");
  act(() => agent.updateSessionMeta({ ...session, activity: "idle", last_outcome: "error" }));
  expect(header.getByRole("status")).toHaveTextContent("等你确认");
  act(() => agent.clearPendingApprovals());
  expect(header.getByRole("status")).toHaveTextContent("出错");
  expect(row).toHaveAttribute("data-session-state", "error");
  act(() => agent.updateSessionMeta({ ...session, activity: "idle", last_outcome: "completed" }));
  expect(header.queryByRole("status")).not.toBeInTheDocument();
});

it("从新建弹窗进入的空项目在 Agent 可用时自动打开一次 Agent 面板，示例或普通进入不打开", async () => {
  useConfigStatusStore.setState({ initialized: true, isEmbeddedAgentConfigured: true });
  vi.spyOn(API, "getWorkspace").mockResolvedValue(makeWorkspaceResponse({
    title: "新作", content_mode: "drama", style: "", characters: {},
    episodes: [{ episode: 1, title: "第 1 集", script_file: "scripts/episode_1.json", item_count: 0 }],
  }));
  markFreshProject("fresh");
  const fresh = await openWorkbench("fresh/episodes/1/script");
  await vi.waitFor(() => expect(fresh.history.at(-1)).toContain("session=new"));
  cleanup();

  markFreshProject("fresh");
  const idea = await openWorkbench("fresh/episodes/1/script?session=new");
  fireEvent.click(await screen.findByRole("button", { name: "关闭 Agent 面板" }));
  expect(idea.history.at(-1)).not.toContain("session=");
  cleanup();

  const plain = await openWorkbench("fresh/episodes/1/script");
  await act(async () => {});
  expect(plain.history.at(-1)).not.toContain("session=");
});
