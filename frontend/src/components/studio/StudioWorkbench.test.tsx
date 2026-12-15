import { act, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { Router } from "wouter";
import { memoryLocation } from "wouter/memory-location";
import { API } from "@/api";
import { episodesApi } from "@/api/episodes";
import { projectsApi } from "@/api/projects";
import { LeaveGuardProvider, useLeaveGuard } from "@/components/shared/edit-unit/LeaveGuard";
import { useAppStore } from "@/stores/app-store";
import { useAuthStore } from "@/stores/auth-store";
import { useProjectsStore } from "@/stores/projects-store";
import { defaultTaskStats } from "@/stores/tasks-store";
import { createDeferred } from "@/test/deferred";
import { makeNarrationSegment, makeTask, makeWorkspaceResponse } from "@/test/factories";
import { FakeSseStream } from "@/test/fakeSseStream";
import { stubMediaElementPlayback } from "@/test/media-element";
import { seedTaskState } from "@/test/task-state";
import { useStudioStore } from "./studio-store";
import { StudioWorkbench } from "./StudioWorkbench";

beforeEach(() => {
  useStudioStore.setState(useStudioStore.getInitialState(), true);
  useAppStore.setState(useAppStore.getInitialState(), true);
  vi.spyOn(projectsApi, "getPendingItems").mockResolvedValue({ pending_items: [] });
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
  FakeSseStream.reset();
});

async function openWorkbench(path: string) {
  const router = memoryLocation({ path: `/app/studio/${path}`, record: true });
  await act(async () => {
    render(<Router hook={router.hook}><StudioWorkbench /></Router>);
  });
  return router;
}

it("导入原文解释改编方式，按字符计数并保护未提交的稿件", async () => {
  vi.spyOn(episodesApi, "getWholeSource").mockResolvedValue(null);
  await openWorkbench("live/source");
  const draft = await screen.findByRole("textbox", { name: "导入原文" });
  const stage = within(screen.getByTestId("studio-stage"));
  expect(stage.getByText("首次导入时，AI 会根据原文生成故事设定 · 价格未知")).toBeVisible();
  expect(stage.getByText(/由 AI 改编为脚本/)).toBeVisible();
  fireEvent.click(stage.getByRole("button", { name: "剧本" }));
  expect(stage.getByText(/台词与画外音逐字保留/)).toBeVisible();
  const pick = stage.getByRole("button", { name: "选择文件" });
  const submit = stage.getByRole("button", { name: "导入原文" });
  fireEvent.change(draft, { target: { value: "🌧雨落。" } });
  expect(stage.getByText("4 字")).toBeVisible();
  expect(pick).toBeDisabled();
  expect(submit).toBeEnabled();
  fireEvent.click(stage.getByRole("button", { name: "清空" }));
  expect(draft).toHaveValue("");
  expect(pick).toBeEnabled();
  expect(submit).toBeDisabled();
});

it("只通知当前项目新增的失败", async () => {
  await openWorkbench("live");
  const task = makeTask({ project_name: "live", task_type: "character", resource_id: "Alice", status: "failed" });
  act(() => seedTaskState({ connected: true, tasks: [task, { ...task, task_id: "t2", project_name: "other" }] }));
  expect(screen.getByRole("button", { name: /工作区通知/ })).toHaveAccessibleName("工作区通知，未读 1 条");
  expect(useAppStore.getState().workspaceNotifications[0]?.target).toMatchObject({ kind: "asset", asset_id: "Alice" });

});

it.each([false, true])("关闭 Agent 后焦点回原会话，已折叠时回组按钮（折叠 %s）", async (collapsed) => {
  vi.mocked(API.listAssistantSessions).mockResolvedValue({
    sessions: [{ id: "s1", project_name: "live", title: "拟稿", status: "idle", created_at: "", updated_at: "" }],
  });
  await openWorkbench("live");
  const group = screen.getByRole("button", { name: "Agent 会话" });
  const row = screen.getByRole("button", { name: /拟稿/ });
  fireEvent.click(row);
  if (collapsed) fireEvent.click(group);
  const close = screen.getByRole("button", { name: "关闭 Agent 面板" });
  close.focus();
  fireEvent.click(close);
  expect(collapsed ? group : row).toHaveFocus();
});

function mockEpisodes() {
  vi.mocked(API.getWorkspace).mockResolvedValue(makeWorkspaceResponse({
    title: "故事", content_mode: "narration", style: "", characters: {},
    episodes: [
      { episode: 1, title: "开篇", script_file: "scripts/custom.json", script_status: "generated" },
      { episode: 2, title: "后续", script_file: "", script_status: "none" },
    ],
  }));
  return vi.spyOn(API, "getScript");
}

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

it("新建成功但刷新失败时，两个入口共享回执，重试只刷新并保留新会话", async () => {
  vi.spyOn(episodesApi, "getWholeSource").mockResolvedValue(null);
  const create = vi.spyOn(episodesApi, "createEpisode").mockResolvedValue({ episode: 9 });
  const router = await openWorkbench("live/source");
  const refresh = vi.mocked(API.getWorkspace).mockClear().mockRejectedValueOnce(new Error("offline"));
  const first = await screen.findByRole("button", { name: "直接新建第 1 集" });
  await act(async () => fireEvent.click(first));
  expect(router.history.at(-1)).toBe("/app/studio/live/source");
  const workspace = createDeferred<Awaited<ReturnType<typeof API.getWorkspace>>>();
  vi.mocked(API.getWorkspace).mockReturnValue(workspace.promise);
  fireEvent.click(within(screen.getByTestId("studio-sidebar")).getByRole("button", { name: /刷新/ }));
  await act(async () => router.navigate("/app/studio/live/source?session=new"));
  await act(async () => workspace.resolve(makeWorkspaceResponse({
    title: "故事", content_mode: "narration", style: "", characters: {},
    episodes: [{ episode: 9, title: "", script_file: "", script_status: "none" }],
  })));
  expect(refresh).toHaveBeenCalledTimes(2);
  expect(create).toHaveBeenCalledTimes(1);
  expect(router.history.at(-1)).toBe("/app/studio/live/episodes/9/script?session=new");
});

it("新建请求返回前切集时保留当前位置，并提示创建成功", async () => {
  mockEpisodes().mockResolvedValue(null);
  const created = createDeferred<{ episode: number }>();
  vi.spyOn(episodesApi, "createEpisode").mockReturnValue(created.promise);
  const router = await openWorkbench("live/episodes/1/script");
  fireEvent.click(screen.getByRole("button", { name: "新建一集" }));
  act(() => router.navigate("/app/studio/live/episodes/2/script"));
  const project = useProjectsStore.getState().currentProjectData!;
  vi.mocked(API.getWorkspace).mockResolvedValue(makeWorkspaceResponse({
    ...project, episodes: [...project.episodes, { episode: 3, title: "", script_file: "" }],
  }));
  await act(async () => created.resolve({ episode: 3 }));
  expect(router.history.at(-1)).toBe("/app/studio/live/episodes/2/script");
  expect(useAppStore.getState().toast?.tone).toBe("success");
});

it.each([
  ["/episodes/2/script", "/episodes/2/script"],
  ["/episodes/1/script?session=new", "/source?session=new"],
])("删除期间变更路由保留新位置或会话 %s", async (path, expected) => {
  vi.spyOn(document.documentElement, "clientWidth", "get").mockReturnValue(1800);
  mockEpisodes().mockResolvedValue(null);
  const deletion = createDeferred<Awaited<ReturnType<typeof episodesApi.deleteEpisode>>>();
  vi.spyOn(episodesApi, "deleteEpisode").mockReturnValue(deletion.promise);
  const router = await openWorkbench("live/episodes/1/script");
  const user = userEvent.setup();
  screen.getByRole("button", { name: "「开篇」的操作" }).focus();
  await user.keyboard("{Enter}");
  await user.click(screen.getByRole("menuitem", { name: "删除" }));
  act(() => router.navigate("/app/studio/live" + path));
  await act(async () => deletion.resolve({ status: "deleted", impact: { revision: "r1" } }));
  expect(router.history.at(-1)).toBe("/app/studio/live" + expected);
});

it("原文读取失败可单独重试，窄侧栏下进度列表按播出顺序显示并可移动和删除", async () => {
  vi.spyOn(document.documentElement, "clientWidth", "get").mockReturnValue(480);
  vi.mocked(API.getWorkspace).mockResolvedValue(makeWorkspaceResponse({
    title: "故事", content_mode: "narration", style: "", characters: {},
    whole_source_files: [{ source_file: "book.txt" }],
    episodes: [{ episode: 9, title: "", script_file: "" }, { episode: 4, title: "结尾", script_file: "" }],
  }));
  vi.spyOn(episodesApi, "getWholeSource").mockRejectedValueOnce(new Error("offline")).mockResolvedValue({
    text: "原文内容", source_kind: "novel", revision: "r1", source_file: "book.txt", offset: 0,
  });
  const router = await openWorkbench("live/source");
  expect(await screen.findByText("offline")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "重试" }));
  expect(await screen.findByText("原文内容")).toBeVisible();
  expect(screen.queryByText("offline")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "打开项目概览" }));
  const list = within(screen.getByTestId("studio-inspector"));
  const first = list.getByRole("button", { name: /^第 1 集/ });
  expect(first).toHaveTextContent("01");
  const user = userEvent.setup();
  list.getByRole("button", { name: "「第 1 集」的操作" }).focus();
  await user.keyboard("{Enter}");
  expect(screen.getByRole("menuitem", { name: "下移" })).toBeEnabled();
  expect(screen.getByRole("menuitem", { name: "删除" })).toBeEnabled();
  await user.keyboard("{Escape}");
  fireEvent.click(first);
  expect(router.history.at(-1)).toBe("/app/studio/live/episodes/9/script");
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
  fireEvent.click(await screen.findByRole("button", { name: "全集" }));
  await act(async () => router.navigate("/app/studio/live/episodes/1/shots?shot=E1S01&preview=video&t=2.25"));
  const stage = screen.getByTestId("studio-stage");
  const video = stage.querySelector("video")!;
  fireEvent.loadedMetadata(video);
  expect(video.currentTime).toBe(2.25);
  expect.soft(video.closest("[inert]")).toBeNull();
  pause.mockClear();
  fireEvent.click(within(stage).getByRole("button", { name: "放大查看" }));
  const dialog = await screen.findByRole("dialog");
  expect.soft(dialog.querySelector("video")).toHaveAttribute("src", expect.stringContaining("/videos/a.mp4"));
  expect(pause.mock.contexts).toContain(video);
});

it("顶栏按键切阶段，脚本页改名只保存一次，取消编辑保留旧标题", async () => {
  mockEpisodes().mockResolvedValue(null);
  const rename = vi.spyOn(episodesApi, "updateEpisodeTitle").mockResolvedValue({ success: true, episode: { episode: 1, title: "初雪" } });
  const router = await openWorkbench("live/episodes/1/script");
  const refresh = vi.spyOn(useProjectsStore.getState(), "refreshProject").mockResolvedValue("success");
  const bar = within(screen.getByTestId("studio-topbar"));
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

it("待处理项与下一步合并为单一入口，选中后跳转并提供返回入口，收起的侧栏保留会话短标题", async () => {
  mockEpisodes().mockResolvedValue(null);
  vi.mocked(API.listAssistantSessions).mockResolvedValue({
    sessions: [{ id: "s1", project_name: "live", title: "修正夜景灯光", status: "idle", created_at: "", updated_at: "" }],
  });
  vi.mocked(projectsApi.getPendingItems).mockResolvedValue({ pending_items: [
    { stage: "script", target: { kind: "episode", episode_id: 2 }, reason: "missing_script", action: "write_script", shot_number: null },
  ] });
  const router = await openWorkbench("live/episodes/1/script");
  expect(screen.getByRole("button", { name: /修正夜景灯光/ })).toHaveTextContent("修正夜景");
  fireEvent.click(screen.getByTestId("studio-next-step"));
  const panel = await screen.findByRole("dialog", { name: "待处理清单" });
  fireEvent.click(within(panel).getByRole("button", { name: /第 2 集/ }));
  expect(router.history.at(-1)).toMatch(/episodes\/2\/script$/);
  expect(screen.getByTestId("studio-return")).toHaveTextContent("返回原处");
  fireEvent.click(screen.getByRole("button", { name: "不再返回" }));
  expect(screen.getByTestId("studio-next-step")).toBeInTheDocument();
});

it("下一步菜单显示原因与操作，无待处理项时仍可打开查看", async () => {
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
    ],
  }));
  vi.spyOn(API, "getScript").mockResolvedValue(null);
  await openWorkbench("live/episodes/1/script");
  const bar = within(screen.getByTestId("studio-topbar"));
  expect(bar.getByRole("button", { name: /分镜/ })).toHaveTextContent("2");
  expect(bar.getByRole("button", { name: /剪辑/ })).toHaveTextContent("3");
  fireEvent.click(screen.getByRole("button", { name: /^第 2 集/ }));
  expect(bar.getByRole("button", { name: /分镜/ })).not.toHaveTextContent("2");
  expect(bar.getByRole("button", { name: /剪辑/ })).toHaveTextContent("3");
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
